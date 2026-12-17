# Creates/updates the Start menu shortcut that gives NCLTT its own
# identity for Windows notifications (so pop-ups show its name and logo).
# Inputs (environment): NCLAT_LNK (shortcut path), NCLAT_TARGET (exe path), NCLAT_ARGS, NCLAT_DESC, NCLAT_AUMID.
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;

[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
interface IShellLinkW {
  void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder f, int cch, IntPtr pfd, uint flags);
  void GetIDList(out IntPtr ppidl);
  void SetIDList(IntPtr pidl);
  void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch);
  void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch);
  void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch);
  void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetHotkey(out short k);
  void SetHotkey(short k);
  void GetShowCmd(out int c);
  void SetShowCmd(int c);
  void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch, out int i);
  void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string s, int i);
  void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string s, uint r);
  void Resolve(IntPtr hwnd, uint flags);
  void SetPath([MarshalAs(UnmanagedType.LPWStr)] string s);
}

[StructLayout(LayoutKind.Sequential, Pack = 4)]
struct PropertyKey { public Guid fmtid; public uint pid; }

[StructLayout(LayoutKind.Explicit)]
struct PropVariant { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr p; }

[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
interface IPropertyStore {
  void GetCount(out uint c);
  void GetAt(uint i, out PropertyKey k);
  void GetValue(ref PropertyKey k, out PropVariant v);
  void SetValue(ref PropertyKey k, ref PropVariant v);
  void Commit();
}

[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0000010b-0000-0000-C000-000000000046")]
interface IPersistFile {
  void GetClassID(out Guid c);
  [PreserveSig] int IsDirty();
  void Load([MarshalAs(UnmanagedType.LPWStr)] string f, uint mode);
  void Save([MarshalAs(UnmanagedType.LPWStr)] string f, bool remember);
  void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string f);
  void GetCurFile(out IntPtr f);
}

[ComImport, Guid("00021401-0000-0000-C000-000000000046")]
class CShellLink {}

public static class NclatShortcut {
  public static void Make(string lnk, string target, string args, string desc, string aumid) {
    var link = (IShellLinkW)new CShellLink();
    link.SetPath(target);
    link.SetWorkingDirectory(System.IO.Path.GetDirectoryName(target));
    link.SetIconLocation(target, 0);
    if (!string.IsNullOrEmpty(args)) link.SetArguments(args);
    link.SetDescription(desc);
    var store = (IPropertyStore)link;
    // PKEY_AppUserModel_ID
    var key = new PropertyKey { fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = 5 };
    var val = new PropVariant { vt = 31 /* VT_LPWSTR */, p = Marshal.StringToCoTaskMemUni(aumid) };
    try { store.SetValue(ref key, ref val); store.Commit(); }
    finally { Marshal.FreeCoTaskMem(val.p); }
    ((IPersistFile)link).Save(lnk, true);
  }
}
'@
[NclatShortcut]::Make($env:NCLAT_LNK, $env:NCLAT_TARGET, $env:NCLAT_ARGS, $env:NCLAT_DESC, $env:NCLAT_AUMID)
'shortcut ok'
