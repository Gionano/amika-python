"""Ed25519 verification using the OpenSSL 3 EVP library shipped with CPython."""

from contextlib import contextmanager
import ctypes as C
from functools import lru_cache
import os
from pathlib import Path
import sys

_PTR = C.c_void_p
_SIZE = C.c_size_t


def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, result
    return fn


@lru_cache(maxsize=1)
def openssl():
    if os.name == 'nt':
        base = Path(sys._MEIPASS) if getattr(sys, 'frozen', False) else Path(sys.base_prefix) / 'DLLs'
        library = base / 'libcrypto-3-x64.dll'
    else:
        library = 'libcrypto.so.3'
    lib = C.CDLL(str(library))
    bind(lib, 'EVP_PKEY_new_raw_public_key_ex', _PTR, _PTR, C.c_char_p, _PTR, _PTR, _SIZE)
    bind(lib, 'EVP_PKEY_free', None, _PTR)
    bind(lib, 'EVP_MD_CTX_new', _PTR)
    bind(lib, 'EVP_MD_CTX_free', None, _PTR)
    bind(lib, 'EVP_DigestVerifyInit', C.c_int, _PTR, _PTR, _PTR, _PTR, _PTR)
    bind(lib, 'EVP_DigestVerify', C.c_int, _PTR, _PTR, _SIZE, _PTR, _SIZE)
    return lib


@contextmanager
def digest_context(lib, pkey):
    if not pkey:
        raise ValueError('Invalid Ed25519 key.')
    try:
        context = lib.EVP_MD_CTX_new()
        if not context:
            raise ValueError('OpenSSL context unavailable.')
        try:
            yield context
        finally:
            lib.EVP_MD_CTX_free(context)
    finally:
        lib.EVP_PKEY_free(pkey)


def verified(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    try:
        lib = openssl()
        key = lib.EVP_PKEY_new_raw_public_key_ex(None, b'ED25519', None, public, len(public))
        with digest_context(lib, key) as ctx:
            return (lib.EVP_DigestVerifyInit(ctx, None, None, None, key) == 1 and
                    lib.EVP_DigestVerify(ctx, signature, len(signature), message, len(message)) == 1)
    except (OSError, AttributeError, ValueError):
        return False
