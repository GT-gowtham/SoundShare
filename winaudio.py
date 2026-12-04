"""Windows audio helpers for SoundShare (Core Audio via pycaw/comtypes + ctypes).

- DeviceVolume   real Windows volume, mute and left/right balance of an output device
- list_app_sessions()  apps that currently have audio, on every output device
- AppRouter      per-app output device (the same setting as Windows Settings >
                 Sound > Volume mixer > App output device)
- app_icon_image() / app_display_name()  icon and friendly name of an .exe

All COM objects are created and used on the UI thread only.
"""
import ctypes
import os
from ctypes import POINTER, WINFUNCTYPE, byref, c_int, c_long, c_uint, c_void_p, cast, wintypes

from comtypes import CLSCTX_ALL, GUID, CoCreateInstance
from pycaw.constants import CLSID_MMDeviceEnumerator
from pycaw.pycaw import (IAudioEndpointVolume, IAudioSessionControl2, IAudioSessionManager2,
                         IMMDeviceEnumerator, ISimpleAudioVolume)

_enum = None


def _enumerator():
    global _enum
    if _enum is None:
        _enum = CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
    return _enum


def _activate(dev_id, iface):
    # QueryInterface (not ctypes.cast) so the new pointer holds its own reference;
    # a cast pointer would be released twice by the garbage collector and crash.
    dev = _enumerator().GetDevice(dev_id)
    return dev.Activate(iface._iid_, CLSCTX_ALL, None).QueryInterface(iface)


# ---- device volume ---------------------------------------------------------
class DeviceVolume:
    """The real Windows volume of one output device (what the taskbar slider shows)."""

    def __init__(self, dev_id):
        self.ev = _activate(dev_id, IAudioEndpointVolume)

    def get(self):
        return int(round(self.ev.GetMasterVolumeLevelScalar() * 100))

    def set(self, percent):
        self.ev.SetMasterVolumeLevelScalar(max(0.0, min(1.0, percent / 100.0)), None)

    def muted(self):
        return bool(self.ev.GetMute())

    def set_muted(self, on):
        self.ev.SetMute(1 if on else 0, None)

    def supports_balance(self):
        """False for Bluetooth headphones with hardware (AVRCP) volume: Windows keeps their
        left and right levels locked together, so ears are done in SoundShare's own mix."""
        try:
            return self.ev.GetChannelCount() >= 2 and not (self.ev.QueryHardwareSupport() & 1)
        except Exception:
            return False

    def ear(self):
        """'L', 'R' or 'Both' from the left/right channel levels."""
        if self.ev.GetChannelCount() < 2:
            return "Both"
        left = self.ev.GetChannelVolumeLevelScalar(0)
        right = self.ev.GetChannelVolumeLevelScalar(1)
        if left > 0.005 and right <= 0.005:
            return "L"
        if right > 0.005 and left <= 0.005:
            return "R"
        return "Both"

    def set_ear(self, which):
        if self.ev.GetChannelCount() < 2:
            return
        level = max(self.ev.GetMasterVolumeLevelScalar(), 0.01)
        self.ev.SetChannelVolumeLevelScalar(0, 0.0 if which == "R" else level, None)
        self.ev.SetChannelVolumeLevelScalar(1, 0.0 if which == "L" else level, None)


# ---- processes -------------------------------------------------------------
_k32 = ctypes.windll.kernel32
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                            POINTER(wintypes.DWORD)]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


def process_path(pid):
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if _k32.QueryFullProcessImageNameW(h, 0, buf, byref(size)):
            return buf.value
        return None
    finally:
        _k32.CloseHandle(h)


def list_app_sessions(device_ids, skip_pids=()):
    """Apps with audio, grouped by exe: {exe: {path, pids, playing, volumes}}."""
    apps = {}
    for dev_id in device_ids:
        try:
            sessions = _activate(dev_id, IAudioSessionManager2).GetSessionEnumerator()
            count = sessions.GetCount()
        except Exception:
            continue
        for i in range(count):
            try:
                ctl = sessions.GetSession(i).QueryInterface(IAudioSessionControl2)
                pid = ctl.GetProcessId()
                state = ctl.GetState()  # 0 inactive, 1 active, 2 expired
                if pid == 0 or pid in skip_pids or state == 2:
                    continue
                path = process_path(pid)
                if not path:
                    continue
                exe = os.path.basename(path).lower()
                if exe in ("audiodg.exe", "svchost.exe"):
                    continue
                a = apps.setdefault(exe, {"path": path, "pids": set(), "playing": False, "volumes": []})
                a["pids"].add(pid)
                a["playing"] = a["playing"] or state == 1
                a["volumes"].append(ctl.QueryInterface(ISimpleAudioVolume))
            except Exception:
                continue
    return apps


# ---- per-app output device ---------------------------------------------------
_RENDER_IFACE = "{e6327cad-dcec-4949-ae8a-991e976a79d2}"
_cb = ctypes.windll.combase
_cb.WindowsCreateString.argtypes = [wintypes.LPCWSTR, c_uint, POINTER(c_void_p)]
_cb.WindowsDeleteString.argtypes = [c_void_p]
_cb.WindowsGetStringRawBuffer.argtypes = [c_void_p, POINTER(c_uint)]
_cb.WindowsGetStringRawBuffer.restype = wintypes.LPCWSTR
_cb.RoGetActivationFactory.argtypes = [c_void_p, POINTER(GUID), POINTER(c_void_p)]


def _hstring(s):
    h = c_void_p()
    _cb.WindowsCreateString(s, len(s), byref(h))
    return h


class AppRouter:
    """Windows' per-app default output (IAudioPolicyConfigFactory, Windows 10 1803+)."""

    IIDS = ("{ab3d4648-e242-459f-b02f-541c70306324}",   # Windows 10 21H2+ and Windows 11
            "{2a59116d-6c4f-45e0-a74f-707e3fef9258}")   # older Windows 10

    def __init__(self):
        self.factory = None
        name = _hstring("Windows.Media.Internal.AudioPolicyConfig")
        try:
            for iid in self.IIDS:
                f = c_void_p()
                if _cb.RoGetActivationFactory(name, byref(GUID(iid)), byref(f)) == 0 and f.value:
                    self.factory = f
                    break
        finally:
            _cb.WindowsDeleteString(name)
        if self.factory:
            vtbl = cast(cast(self.factory, POINTER(c_void_p))[0], POINTER(c_void_p))
            self._set = WINFUNCTYPE(c_long, c_void_p, c_uint, c_int, c_int, c_void_p)(vtbl[25])
            self._get = WINFUNCTYPE(c_long, c_void_p, c_uint, c_int, c_int, POINTER(c_void_p))(vtbl[26])

    @property
    def available(self):
        return self.factory is not None

    def set_device(self, pid, dev_id):
        """Send this process to dev_id; dev_id=None returns it to the Windows default."""
        if not self.factory:
            return False
        h = _hstring(f"\\\\?\\SWD#MMDEVAPI#{dev_id}#{_RENDER_IFACE}") if dev_id else c_void_p()
        try:
            ok = True
            for role in (0, 1):  # eConsole, eMultimedia
                ok = self._set(self.factory, pid, 0, role, h) == 0 and ok
            return ok
        finally:
            if dev_id:
                _cb.WindowsDeleteString(h)

    def get_device(self, pid):
        if not self.factory:
            return None
        out = c_void_p()
        if self._get(self.factory, pid, 0, 1, byref(out)) != 0 or not out.value:
            return None
        try:
            s = _cb.WindowsGetStringRawBuffer(out, None) or ""
        finally:
            _cb.WindowsDeleteString(out)
        if "MMDEVAPI#" in s:
            return s.split("MMDEVAPI#", 1)[1].split("#", 1)[0]
        return None


# ---- app icon and name -------------------------------------------------------
class _SHFILEINFOW(ctypes.Structure):
    _fields_ = [("hIcon", wintypes.HICON), ("iIcon", c_int), ("dwAttributes", wintypes.DWORD),
                ("szDisplayName", wintypes.WCHAR * 260), ("szTypeName", wintypes.WCHAR * 80)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", c_long), ("biHeight", c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", c_long), ("biYPelsPerMeter", c_long),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


_sh = ctypes.windll.shell32
_u32 = ctypes.windll.user32
_gdi = ctypes.windll.gdi32
_sh.SHGetFileInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, POINTER(_SHFILEINFOW), c_uint, c_uint]
_sh.SHGetFileInfoW.restype = c_void_p
_u32.DrawIconEx.argtypes = [wintypes.HDC, c_int, c_int, wintypes.HICON, c_int, c_int, c_uint,
                            wintypes.HBRUSH, c_uint]
_u32.DestroyIcon.argtypes = [wintypes.HICON]
_gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi.CreateCompatibleDC.restype = wintypes.HDC
_gdi.CreateDIBSection.argtypes = [wintypes.HDC, POINTER(_BITMAPINFOHEADER), c_uint,
                                  POINTER(c_void_p), wintypes.HANDLE, wintypes.DWORD]
_gdi.CreateDIBSection.restype = wintypes.HBITMAP
_gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi.SelectObject.restype = wintypes.HGDIOBJ
_gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi.DeleteDC.argtypes = [wintypes.HDC]


def app_icon_image(path, size=32):
    """The exe's own icon as a PIL image (None when it has none)."""
    from PIL import Image
    info = _SHFILEINFOW()
    if not _sh.SHGetFileInfoW(path, 0, byref(info), ctypes.sizeof(info), 0x100) or not info.hIcon:
        return None  # 0x100 = SHGFI_ICON (large, 32 px)
    hdc = _gdi.CreateCompatibleDC(None)
    bmi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), size, -size, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = c_void_p()
    hbm = _gdi.CreateDIBSection(hdc, byref(bmi), 0, byref(bits), None, 0)
    old = _gdi.SelectObject(hdc, hbm)
    try:
        _u32.DrawIconEx(hdc, 0, 0, info.hIcon, size, size, 0, None, 3)  # DI_NORMAL
        raw = ctypes.string_at(bits, size * size * 4)
        img = Image.frombuffer("RGBA", (size, size), raw, "raw", "BGRA", 0, 1).copy()
        if img.getextrema()[3][1] == 0:  # old icons without alpha
            img.putalpha(255)
        return img
    finally:
        _gdi.SelectObject(hdc, old)
        _gdi.DeleteObject(hbm)
        _gdi.DeleteDC(hdc)
        _u32.DestroyIcon(info.hIcon)


_ver = ctypes.windll.version
_ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, POINTER(wintypes.DWORD)]
_ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, c_void_p]
_ver.VerQueryValueW.argtypes = [c_void_p, wintypes.LPCWSTR, POINTER(c_void_p), POINTER(c_uint)]


def app_display_name(path):
    """'Google Chrome' for chrome.exe: the exe's FileDescription, else its file name."""
    fallback = os.path.splitext(os.path.basename(path))[0].replace("_", " ").title()
    try:
        size = _ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return fallback
        buf = ctypes.create_string_buffer(size)
        if not _ver.GetFileVersionInfoW(path, 0, size, buf):
            return fallback
        p, n = c_void_p(), c_uint()
        langs = ["040904b0", "040904e4"]
        if _ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", byref(p), byref(n)) and n.value >= 4:
            code = cast(p, POINTER(wintypes.WORD * 2)).contents
            langs.insert(0, f"{code[0]:04x}{code[1]:04x}")
        for lang in langs:
            if _ver.VerQueryValueW(buf, f"\\StringFileInfo\\{lang}\\FileDescription", byref(p), byref(n)) \
                    and n.value > 1:
                text = ctypes.wstring_at(p, n.value).rstrip("\0").strip()
                if text:
                    return text
    except Exception:
        pass
    return fallback
