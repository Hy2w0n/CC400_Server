"""Windows user-bound encrypted DB profiles. Never store plaintext credentials."""
from pathlib import Path
import ctypes,json,os
from ctypes import wintypes

class Blob(ctypes.Structure):
    _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]

def crypt(data, decrypt=False):
    if os.name!='nt':raise RuntimeError('Windows profile required')
    buffer=ctypes.create_string_buffer(data)
    source=Blob(len(data),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_ubyte)))
    target=Blob()
    library=ctypes.WinDLL('crypt32',use_last_error=True)
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.LocalFree.argtypes=[wintypes.HLOCAL];kernel.LocalFree.restype=wintypes.HLOCAL
    if decrypt:
        fn=library.CryptUnprotectData
        fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
        fn.restype=wintypes.BOOL
        ok=fn(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target))
    else:
        fn=library.CryptProtectData
        fn.argtypes=[ctypes.POINTER(Blob),wintypes.LPCWSTR,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
        fn.restype=wintypes.BOOL
        ok=fn(ctypes.byref(source),'ColdChain DB profile',None,None,None,1,ctypes.byref(target))
    if not ok:raise RuntimeError('Encrypted profile operation failed')
    try:return ctypes.string_at(target.data,target.size)
    finally:kernel.LocalFree(ctypes.cast(target.data,wintypes.HLOCAL))

def path(name):
    if name not in ('local','dashboard','ingest','backup'):raise ValueError('Unknown profile')
    return Path(os.environ['LOCALAPPDATA'])/'ColdChain/aws-ingest-20261122'/(name+'.dpapi')

def save_profile(name,params):
    target=path(name);target.parent.mkdir(parents=True,exist_ok=True)
    temporary=target.with_suffix('.tmp')
    temporary.write_bytes(crypt(json.dumps(params).encode('utf-8')))
    os.replace(temporary,target)

def rds_ca_file(fallback):
    """Use the Windows libpq-compatible location for the existing public RDS CA bundle."""
    installed = Path(os.environ['LOCALAPPDATA']) / 'ColdChain' / 'rds-ca.pem'
    return installed if installed.is_file() else Path(fallback)


def load_profile(name):
    profile = json.loads(crypt(path(name).read_bytes(), decrypt=True))
    ca = profile.get('sslrootcert')
    if ca and Path(ca).name == 'rds-ca.pem' and profile.get('sslmode') == 'verify-full':
        profile['sslrootcert'] = str(rds_ca_file(ca))
    return profile
