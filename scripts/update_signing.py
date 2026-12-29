"""Build host only. Keep the prototype Ed25519 signing identity under Windows DPAPI."""

import ctypes as C
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from amika.settings.secrets import dpapi  # noqa: E402
from amika.updates.signature import bind, digest_context, openssl, verified  # noqa: E402

IDENTITY = ROOT / '.local/release-signing/prototype.dpapi'


def sign(seed: bytes, data: bytes) -> tuple[bytes, bytes]:
    """Return public key and detached signature. Never serialize a plaintext seed."""
    if len(seed) != 32:
        raise ValueError('Invalid signing identity.')
    lib = openssl()
    ptr, size = C.c_void_p, C.c_size_t
    new = bind(lib, 'EVP_PKEY_new_raw_private_key_ex', ptr, ptr, C.c_char_p, ptr, ptr, size)
    get = bind(lib, 'EVP_PKEY_get_raw_public_key', C.c_int, ptr, ptr, C.POINTER(size))
    init = bind(lib, 'EVP_DigestSignInit', C.c_int, ptr, ptr, ptr, ptr, ptr)
    digest = bind(lib, 'EVP_DigestSign', C.c_int, ptr, ptr, C.POINTER(size), ptr, size)
    public, signature = C.create_string_buffer(32), C.create_string_buffer(64)
    pub_size, sig_size = size(32), size(64)
    key = new(None, b'ED25519', None, seed, 32)
    with digest_context(lib, key) as ctx:
        if (get(key, public, C.byref(pub_size)) != 1 or pub_size.value != 32
                or init(ctx, None, None, None, key) != 1
                or digest(ctx, signature, C.byref(sig_size), data, len(data)) != 1
                or sig_size.value != 64 or not verified(public.raw, data, signature.raw)):
            raise RuntimeError('Ed25519 signing failed.')
    return public.raw, signature.raw


def prototype_signature(data: bytes, *, identity=IDENTITY):
    if identity.resolve() != identity or identity.stat().st_nlink != 1:
        raise ValueError('Unsafe identity location.')
    with identity.open('rb') as stream:
        protected = stream.read(4097)
    if not 32 < len(protected) <= 4096:
        raise ValueError('Invalid protected identity.')
    return sign(dpapi('unprotect', protected), data)


def initialize(identity=IDENTITY):
    if identity.resolve() != identity:
        raise ValueError('Unsafe identity location.')
    identity.parent.mkdir(parents=True, exist_ok=True)
    protected = dpapi('protect', os.urandom(32))
    with identity.open('xb') as stream:
        stream.write(protected)
        stream.flush()
        os.fsync(stream.fileno())
    return prototype_signature(b'Amika prototype release identity', identity=identity)[0]


if __name__ == '__main__':
    if sys.argv[1:] == ['init-prototype']:
        print('Public verification key', initialize().hex())
    elif sys.argv[1:] == ['public']:
        print('Public verification key', prototype_signature(b'Amika prototype release identity')[0].hex())
    else:
        raise SystemExit('Use init-prototype once or public to check the verification key.')
