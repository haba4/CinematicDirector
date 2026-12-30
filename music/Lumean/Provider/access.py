import ctypes
from ctypes import wintypes
import json
import re


TARGET = 'Cinematic_Astra/Provider/v1'
GENERIC = 1


class ProfileError(ValueError):
    pass


class Credential(ctypes.Structure):
    _fields_ = [
        ('Flags', wintypes.DWORD), ('Type', wintypes.DWORD),
        ('TargetName', wintypes.LPWSTR), ('Comment', wintypes.LPWSTR),
        ('LastWritten', wintypes.FILETIME), ('CredentialBlobSize', wintypes.DWORD),
        ('CredentialBlob', ctypes.c_void_p), ('Persist', wintypes.DWORD),
        ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
        ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR),
    ]


def load():
    vault = ctypes.WinDLL('Advapi32', use_last_error=True)
    entry = ctypes.POINTER(Credential)()
    if not vault.CredReadW(TARGET, GENERIC, 0, ctypes.byref(entry)):
        if ctypes.get_last_error() == 1168:
            raise ProfileError('Windows profile not found: ' + TARGET)
        raise ProfileError('Cannot read Windows profile: ' + TARGET)
    try:
        raw = ctypes.string_at(entry.contents.CredentialBlob, entry.contents.CredentialBlobSize)
    finally:
        vault.CredFree(entry)
    try:
        values = json.loads(raw.decode('utf-16-le'))
    except (ValueError, RecursionError):
        raise ProfileError('Invalid Windows profile format: ' + TARGET) from None
    if not isinstance(values, dict):
        raise ProfileError('Expected Windows profile object: ' + TARGET)
    profile = {
        'LUMEAN_API_KEY': values.get('LUMEAN_API_KEY'),
        'ASTRA_PROXY': values.get('ASTRA_PROXY'),
        'CINEMATIC_PROXY_AUTH': values.get('NIKOAPI_PROXY_AUTH'),
    }
    if not isinstance(profile['LUMEAN_API_KEY'], str) or not re.fullmatch(r'[!-~]+', profile['LUMEAN_API_KEY']):
        raise ProfileError('Missing or invalid Lumean API key')
    proxy = profile['ASTRA_PROXY']
    if not isinstance(proxy, str) or not re.fullmatch(r'[A-Za-z0-9.-]+:[0-9]{1,5}', proxy):
        raise ProfileError('Missing or invalid proxy host:port')
    if not 0 < int(proxy.split(':')[1]) <= 65535:
        raise ProfileError('Invalid proxy port')
    auth = profile['CINEMATIC_PROXY_AUTH']
    if not isinstance(auth, str) or not re.fullmatch(r'[^:\r\n]+:[^\r\n]+', auth):
        raise ProfileError('Missing or invalid proxy credentials')
    return profile
