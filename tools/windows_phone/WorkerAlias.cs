using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

// Inspect the link itself, without following it. Do not repair or create it.
public static class WorkerAlias {
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern SafeFileHandle CreateFileW(string path, uint access, uint share,
        IntPtr security, uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError=true)]
    private static extern bool DeviceIoControl(SafeFileHandle h, uint code, IntPtr input,
        uint inputSize, [Out] byte[] output, uint outputSize, out uint used, IntPtr overlapped);

    public static bool Matches(byte[] data, uint used, string family, string app, string image) {
        return Classify(data,used,family,app,image)=="match";
    }
    private static string Classify(byte[] data, uint used, string family, string app, string image) {
        if (data==null || used<18 || used>data.Length || used>16384 ||
            String.IsNullOrEmpty(family) || String.IsNullOrEmpty(app) || String.IsNullOrEmpty(image) ||
            BitConverter.ToUInt32(data,0)!=0x8000001bU ||
            BitConverter.ToUInt16(data,4)+8!=used || (used%2)!=0 ||
            BitConverter.ToUInt32(data,8)!=3) return "format";
        string fields;
        try {fields=new UnicodeEncoding(false,false,true).GetString(data,12,(int)used-12);}
        catch (DecoderFallbackException) {return "format";}
        string[] s=fields.Split('\0');
        if (s.Length<4 || s[s.Length-1]!="") return "format";
        if (s[0]!=family) return "family";
        if (s[1]!=family+"!"+app) return "app";
        if (!String.Equals(s[2],image,StringComparison.OrdinalIgnoreCase)) return "image";
        // v3 desktop bridge has a fourth string: application type "0".
        // Do not accept an omitted type, a sandboxed app, or opaque extra fields.
        if(s.Length<5 || s[3]!="0") return "extension";
        for(int i=4;i<s.Length;i++) if(s[i].Length!=0) return "extension";
        return "match";
    }

    public static SafeFileHandle OpenExact(string path,string family,string app,string image) {
        SafeFileHandle h=CreateFileW(path,0,1,IntPtr.Zero,3,0x00200000,IntPtr.Zero);
        if(h.IsInvalid){h.Dispose();throw new IOException("Worker alias unavailable");}
        try {
            byte[] data=new byte[16384]; uint used;
            if(!DeviceIoControl(h,0x000900a8,IntPtr.Zero,0,data,(uint)data.Length,out used,IntPtr.Zero))
                throw new IOException("alias-read");
            string result=Classify(data,used,family,app,image);
            if(result!="match")throw new IOException("alias-"+result);
            return h; // Deny writes and deletes until owned activation returns.
        } catch {h.Dispose();throw;}
    }
}
