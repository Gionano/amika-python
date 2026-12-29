"""Verify the bytes that will be passed to CreateProcess, including publisher for stable."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import hashlib
import os
from uuid import UUID

from .manifest import UpdateError
from .store import pinned_file

# Pin the publisher's SHA-256 leaf certificate fingerprint as part of stable approval.
STABLE_PUBLISHER = b''


def trusted_publisher(path, fingerprint):
    """WinVerifyTrust plus the certificate of the actual trusted signer."""
    if os.name != 'nt' or len(fingerprint) != 32:
        return False
    p = C.c_void_p

    class FileInfo(C.Structure):
        _fields_ = [('size', W.DWORD), ('path', W.LPCWSTR), ('file', W.HANDLE), ('subject', p)]

    class Trust(C.Structure):
        _fields_ = [
            ('size', W.DWORD), ('callback', p), ('sip', p), ('ui', W.DWORD),
            ('revocation', W.DWORD), ('choice', W.DWORD), ('info', p), ('action', W.DWORD),
            ('state', W.HANDLE), ('url', W.LPWSTR), ('flags', W.DWORD),
            ('context', W.DWORD), ('signature', p),
        ]

    class Signer(C.Structure):
        _fields_ = [('size', W.DWORD), ('as_of', W.FILETIME), ('count', W.DWORD),
                    ('certificates', p)]

    class ProviderCert(C.Structure):
        _fields_ = [('size', W.DWORD), ('context', p)]

    action = C.create_string_buffer(UUID('00AAC56B-CD44-11d0-8CC2-00C04FC295EE').bytes_le)
    info = FileInfo(C.sizeof(FileInfo), str(path), None, None)
    trust = Trust(size=C.sizeof(Trust), ui=2, revocation=1, choice=1,
                  info=C.addressof(info), action=1, flags=0x80)
    lib = C.WinDLL('wintrust')
    lib.WinVerifyTrust.argtypes = [W.HWND, p, C.POINTER(Trust)]
    lib.WinVerifyTrust.restype = W.LONG
    lib.WTHelperProvDataFromStateData.argtypes = [W.HANDLE]
    lib.WTHelperProvDataFromStateData.restype = p
    lib.WTHelperGetProvSignerFromChain.argtypes = [p, W.DWORD, W.BOOL, W.DWORD]
    lib.WTHelperGetProvSignerFromChain.restype = C.POINTER(Signer)
    prop = C.WinDLL('crypt32').CertGetCertificateContextProperty
    prop.argtypes = [p, W.DWORD, p, C.POINTER(W.DWORD)]
    prop.restype = W.BOOL
    try:
        if lib.WinVerifyTrust(-1, action, C.byref(trust)) != 0 or not trust.state:
            return False
        data = lib.WTHelperProvDataFromStateData(trust.state)
        signer = data and lib.WTHelperGetProvSignerFromChain(data, 0, False, 0)
        if not signer or not signer.contents.count or not signer.contents.certificates:
            return False
        leaf = ProviderCert.from_address(signer.contents.certificates).context
        digest, length = C.create_string_buffer(32), W.DWORD(32)
        return bool(leaf and prop(leaf, 107, digest, C.byref(length)) and length.value == 32
                    and digest.raw == fingerprint)
    finally:
        if trust.state:
            trust.action = 2
            lib.WinVerifyTrust(-1, action, C.byref(trust))


@contextmanager
def verified_installer(path, release):
    with pinned_file(path) as stream:
        if (os.fstat(stream.fileno()).st_size != release.size
                or hashlib.file_digest(stream, 'sha256').hexdigest() != release.sha256):
            raise UpdateError('integrity')
        if release.channel == 'stable' and not trusted_publisher(path, STABLE_PUBLISHER):
            raise UpdateError('publisher')
        yield path


def verify_or_discard(store, release, *, partial=False):
    path = store.payload(release, partial=partial)
    try:
        with verified_installer(path, release):
            pass
    except UpdateError as exc:
        if exc.code in ('integrity', 'publisher'):
            store.discard(release)
        raise
    if partial:
        os.replace(path, store.payload(release))
