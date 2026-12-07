using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

// Loaded in the existing Windows PowerShell process after its image is pinned.
public static class NormalRelay {
    [ComImport, Guid("45BA127D-10A8-46EA-8AB7-56EA9078943C")]
    private class ActivationManager {}
    [ComImport, Guid("2E941141-7F97-4756-BA1D-9DECDE894A3D"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IApplicationActivationManager {
        [PreserveSig] int ActivateApplication([MarshalAs(UnmanagedType.LPWStr)] string app,
            [MarshalAs(UnmanagedType.LPWStr)] string args, uint options, out uint pid);
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SecurityAttributes {public int length; public IntPtr descriptor; public int inherit;}
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(
        string sddl, uint version, out IntPtr descriptor, IntPtr size);
    [DllImport("kernel32.dll")] private static extern IntPtr LocalFree(IntPtr pointer);
    [DllImport("kernel32.dll")] private static extern IntPtr GetStdHandle(int which);
    [DllImport("kernel32.dll")] private static extern uint GetFileType(IntPtr handle);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern SafePipeHandle CreateNamedPipe(string name, uint access, uint mode,
        uint instances, uint outputSize, uint inputSize, uint timeout, ref SecurityAttributes attributes);
    [DllImport("kernel32.dll")] private static extern bool GetNamedPipeClientProcessId(SafePipeHandle pipe,out uint pid);
    [DllImport("kernel32.dll", SetLastError=true)] private static extern SafeProcessHandle OpenProcess(uint access,bool inherit,uint pid);
    [DllImport("kernel32.dll")] private static extern uint WaitForSingleObject(SafeProcessHandle process,uint timeout);
    [DllImport("kernel32.dll")] private static extern bool GetExitCodeProcess(SafeProcessHandle process,out int code);
    [DllImport("kernel32.dll")] private static extern bool GetProcessTimes(SafeProcessHandle process,out long created,out long exit,out long kernel,out long user);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] private static extern int GetPackageFullName(SafeProcessHandle process,ref uint size,StringBuilder name);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] private static extern int GetApplicationUserModelId(SafeProcessHandle process,ref uint size,StringBuilder name);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] private static extern bool QueryFullProcessImageName(SafeProcessHandle process,uint flags,StringBuilder image,ref uint size);
    [DllImport("advapi32.dll")] private static extern bool OpenProcessToken(SafeProcessHandle process,uint access,out SafeAccessTokenHandle token);
    [DllImport("advapi32.dll")] private static extern bool GetTokenInformation(IntPtr token,int kind,IntPtr buffer,uint size,out uint used);

    private static SecurityIdentifier TokenSid(IntPtr token,int kind,int offset) {
        uint used;
        GetTokenInformation(token,kind,IntPtr.Zero,0,out used);
        if (used<offset+IntPtr.Size || used>65536) throw new IOException();
        IntPtr buf=Marshal.AllocHGlobal((int)used);
        try {
            if (!GetTokenInformation(token,kind,buf,used,out used)) throw new IOException();
            return new SecurityIdentifier(Marshal.ReadIntPtr(buf,offset));
        } finally {Marshal.FreeHGlobal(buf);}
    }
    private static string Logon(WindowsIdentity identity) {
        // TokenLogonSid is TOKEN_GROUPS containing exactly the logon group.
        if (TokenSid(identity.Token,25,0).Value!="S-1-16-8192") throw new IOException();
        IntPtr value=Marshal.AllocHGlobal(4);
        try {
            uint used;
            if (!GetTokenInformation(identity.Token,20,value,4,out used) || Marshal.ReadInt32(value)!=0)
                throw new IOException();
        } finally {Marshal.FreeHGlobal(value);}
        return TokenSid(identity.Token,28,IntPtr.Size).Value;
    }
    private static NamedPipeServerStream CreateEndpoint(string name,string logon) {
        IntPtr sd;
        if (!ConvertStringSecurityDescriptorToSecurityDescriptor("D:P(A;;GA;;;"+logon+")",1,out sd,IntPtr.Zero))
            throw new Win32Exception();
        try {
            SecurityAttributes sa=new SecurityAttributes();
            sa.length=Marshal.SizeOf(sa); sa.descriptor=sd;
            // DUPLEX | FIRST_PIPE_INSTANCE | OVERLAPPED; byte mode, REJECT_REMOTE_CLIENTS.
            var h=CreateNamedPipe(@"\\.\pipe\DenwaMate-"+name,0x40080003,8,1,4096,4096,0,ref sa);
            try {
                if (h.IsInvalid) throw new Win32Exception();
                return new NamedPipeServerStream(PipeDirection.InOut,true,false,h);
            } catch {h.Dispose();throw;}
        } finally {LocalFree(sd);}
    }
    private static SafeProcessHandle OpenWorker(uint pid,string app,string package,string image,
                                                long activation,string logon,SecurityIdentifier userSid) {
        var process=OpenProcess(0x101000,false,pid); // SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        try {
            long created,exit,kernel,user;
            uint size=32768;
            var path=new StringBuilder((int)size);
            if (process.IsInvalid || !GetProcessTimes(process,out created,out exit,out kernel,out user) ||
                created<activation || !QueryFullProcessImageName(process,0,path,ref size) ||
                !String.Equals(path.ToString(),image,StringComparison.OrdinalIgnoreCase)) throw new IOException();
            size=1024;
            var value=new StringBuilder((int)size);
            if (GetPackageFullName(process,ref size,value)!=0 || value.ToString()!=package) throw new IOException();
            size=1024; value.Clear();
            if (GetApplicationUserModelId(process,ref size,value)!=0 || value.ToString()!=app) throw new IOException();
            SafeAccessTokenHandle token;
            if (!OpenProcessToken(process,8,out token)) throw new IOException();
            using (token)
            using (var identity=new WindowsIdentity(token.DangerousGetHandle())) {
                if (!userSid.Equals(identity.User) || Logon(identity)!=logon) throw new IOException();
            }
            return process;
        } catch {process.Dispose();throw;}
    }
    private static string RandomHex(int bytes) {
        byte[] value=new byte[bytes];
        using (var rng=RandomNumberGenerator.Create()) rng.GetBytes(value);
        return BitConverter.ToString(value).Replace("-","").ToLowerInvariant();
    }
    private static void ReadExact(Stream input,byte[] bytes,int offset,int count) {
        while (count!=0) {
            int n=input.Read(bytes,offset,count);
            if (n<=0) throw new EndOfStreamException();
            offset+=n; count-=n;
        }
    }
    private static Task<T> Start<T>(Func<T> action) {
        return Task.Factory.StartNew(action,CancellationToken.None,TaskCreationOptions.LongRunning,TaskScheduler.Default);
    }
    private sealed class Pump {
        public long frameStart,stopTime;
        public bool Copy(Stream source,Stream destination,bool fromWsl,bool recovery) {
            byte[] frame=new byte[329];
            bool finish=false;
            for (;;) {
                int tag=source.ReadByte();
                if (tag<0) return !fromWsl || Interlocked.Read(ref stopTime)!=0;
                Interlocked.Exchange(ref frameStart,Stopwatch.GetTimestamp());
                int extra;
                if (tag=='A') extra=328;
                else if (fromWsl && tag=='J') extra=64;
                else if (fromWsl && (tag=='F' || tag=='C' || tag=='E')) extra=32;
                else if (!fromWsl && tag=='K') extra=33;
                else if (!fromWsl && tag=='T') extra=8;
                else if (!fromWsl && recovery && tag=='D') extra=5;
                else if (!fromWsl && !recovery && tag=='U') extra=1;
                else if (!fromWsl && !recovery && tag=='L') extra=6;
                else if (!fromWsl && !recovery && tag=='Z') extra=29;
                else if (!fromWsl && !recovery && tag=='Y') extra=3;
                else if (!fromWsl && !recovery && tag=='M') extra=61;
                else if (!fromWsl && !recovery && tag=='O') extra=136;
                else if ((fromWsl?"PVGSUN":"HVINWQBXR").IndexOf((char)tag)>=0) extra=0;
                else return false;
                // After S exactly one decision (E, U or N) may follow, and nothing else.
                bool decision=tag=='E' || tag=='U' || tag=='N';
                if (fromWsl && ((Interlocked.Read(ref stopTime)!=0)!=decision || finish)) return false;
                frame[0]=(byte)tag;
                ReadExact(source,frame,1,extra);
                destination.Write(frame,0,extra+1);
                if (fromWsl && tag=='S') Interlocked.Exchange(ref stopTime,Stopwatch.GetTimestamp());
                if (fromWsl && decision) finish=true;
                Interlocked.Exchange(ref frameStart,0);
            }
        }
    }
    private static bool Expired(ref long start,int milliseconds) {
        long stamp=Interlocked.Read(ref start);
        return stamp!=0 && (Stopwatch.GetTimestamp()-stamp)*1000.0/Stopwatch.Frequency>milliseconds;
    }

    public static int Run(string app,string package,string image,int seconds,uint duration,Stream input,Stream output) {
        return Activate(app,package,image,String.Format(CultureInfo.InvariantCulture,
            "--normal-standby {0} {1}",seconds,duration),input,output);
    }
    public static int ConfirmRelease(string app,string package,string image,Stream input,Stream output) {
        return Activate(app,package,image,"--confirm-release",input,output);
    }
    private static int Activate(string app,string package,string image,string operation,Stream input,Stream output) {
        if (GetFileType(GetStdHandle(-10))!=3 || GetFileType(GetStdHandle(-11))!=3) return 67;
        using (var self=WindowsIdentity.GetCurrent()) {
            string logon=Logon(self), name=RandomHex(16), nonce=RandomHex(32);
            using (var pipe=CreateEndpoint(name,logon)) {
                var connection=pipe.BeginWaitForConnection(null,null);
                string args=String.Format(CultureInfo.InvariantCulture,"{0} {1} {2} {3}",
                    operation,name,nonce,Process.GetCurrentProcess().Id);
                long before=DateTime.UtcNow.ToFileTimeUtc();
                uint pid=0;
                var activate=Start(delegate {
                    var manager=(IApplicationActivationManager)new ActivationManager();
                    try {return manager.ActivateApplication(app,args,0,out pid);} // AO_NONE
                    finally {Marshal.FinalReleaseComObject(manager);}
                });
                if (!activate.Wait(4500)) return 66;
                if (activate.Result<0) return 68;
                using (var native=OpenWorker(pid,app,package,image,before,logon,self.User)) {
                    if (!connection.AsyncWaitHandle.WaitOne(4500)) return 66;
                    pipe.EndWaitForConnection(connection);
                    uint client;
                    if (!GetNamedPipeClientProcessId(pipe.SafePipeHandle,out client) || client!=pid ||
                        WaitForSingleObject(native,0)!=258) return 66;
                    var proof=Start(delegate {
                        byte[] hello=new byte[64];
                        ReadExact(pipe,hello,0,hello.Length);
                        if (Encoding.ASCII.GetString(hello)!=nonce) return false;
                        pipe.WriteByte((byte)'Y');
                        return true;
                    });
                    if (!proof.Wait(4500) || !proof.Result) return 66;
                    var incoming=new Pump(); var outgoing=new Pump();
                    bool recovery=operation=="--confirm-release";
                    var toNative=Start(delegate {return incoming.Copy(input,pipe,true,recovery);});
                    var toWsl=Start(delegate {return outgoing.Copy(pipe,output,false,recovery);});
                    long outputEnded=0;
                    for (;;) {
                        uint state=WaitForSingleObject(native,10);
                        if ((toNative.IsCompleted && !toNative.Result) ||
                            // WSL->native may wait while the worker releases its audio pins (<= 4 s cleanup).
                            Expired(ref incoming.frameStart,15000) || Expired(ref outgoing.frameStart,200) ||
                            Expired(ref incoming.stopTime,55000)) return 66; // end decision (<=8s) + WSL reap (50s) overlap
                        if (state==0) {
                            int code;
                            if (!toWsl.Wait(250) || !toWsl.Result || !GetExitCodeProcess(native,out code)) return 66;
                            if ((code==0 || code==20 || code==21) && Interlocked.Read(ref incoming.stopTime)==0)
                                return 66;
                            return code;
                        }
                        if (state!=258) return 66;
                        if (toWsl.IsCompleted) {
                            if (!toWsl.Result || Expired(ref outputEnded,1000)) return 66;
                            if (outputEnded==0) outputEnded=Stopwatch.GetTimestamp();
                        }
                    }
                }
            }
        }
    }
}
