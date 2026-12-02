#pragma once
#include <wbemidl.h>
#include <shellapi.h>
#include <comdef.h>
#include <future>
#pragma comment(lib,"wbemuuid.lib")
#pragma comment(lib,"comsuppw.lib")
#pragma comment(lib,"shell32.lib")
#pragma comment(lib,"oleaut32.lib")

namespace denwamate::phone {
struct ActivationPipe {
    winrt::handle server,pipe;

    static bool hex(std::wstring_view text,size_t length) {
        return text.size()==length && text.find_first_not_of(L"0123456789abcdef")==text.npos;
    }
    static bool same_owner(HANDLE process) {
        auto token=[](HANDLE proc){
            HANDLE raw=nullptr;
            winrt::check_bool(OpenProcessToken(proc,TOKEN_QUERY,&raw));
            return winrt::handle(raw);
        };
        auto self=token(GetCurrentProcess()),other=token(process);
        auto info=[](HANDLE h,TOKEN_INFORMATION_CLASS kind){
            DWORD size=0;
            GetTokenInformation(h,kind,nullptr,0,&size);
            if(!size || size>65536)throw winrt::hresult_access_denied();
            std::vector<BYTE> buf(size);
            winrt::check_bool(GetTokenInformation(h,kind,buf.data(),size,&size));
            return buf;
        };
        auto user=info(self.get(),TokenUser),peer=info(other.get(),TokenUser);
        auto logon=info(self.get(),TokenStatistics),peer_logon=info(other.get(),TokenStatistics);
        auto elevation=info(other.get(),TokenElevation);
        auto integrity=info(self.get(),TokenIntegrityLevel),level=info(other.get(),TokenIntegrityLevel);
        return EqualSid(reinterpret_cast<TOKEN_USER*>(user.data())->User.Sid,
                        reinterpret_cast<TOKEN_USER*>(peer.data())->User.Sid) &&
            EqualSid(reinterpret_cast<TOKEN_MANDATORY_LABEL*>(integrity.data())->Label.Sid,
                     reinterpret_cast<TOKEN_MANDATORY_LABEL*>(level.data())->Label.Sid) &&
            !reinterpret_cast<TOKEN_ELEVATION*>(elevation.data())->TokenIsElevated &&
            info(self.get(),TokenSessionId)==info(other.get(),TokenSessionId) &&
            !memcmp(&reinterpret_cast<TOKEN_STATISTICS*>(logon.data())->AuthenticationId,
                    &reinterpret_cast<TOKEN_STATISTICS*>(peer_logon.data())->AuthenticationId,sizeof(LUID));
    }
    static bool product_invocation(DWORD pid) {
        // A same-logon PowerShell at the expected path is insufficient: bind
        // its actual invocation to this build's fixed, data-only parent script.
        winrt::com_ptr<IWbemLocator> locator;
        winrt::check_hresult(CoCreateInstance(CLSID_WbemLocator,nullptr,CLSCTX_INPROC_SERVER,
            IID_IWbemLocator,locator.put_void()));
        winrt::com_ptr<IWbemServices> svc;
        winrt::check_hresult(locator->ConnectServer(_bstr_t(L"ROOT\\CIMV2"),nullptr,nullptr,nullptr,
            WBEM_FLAG_CONNECT_USE_MAX_WAIT,nullptr,nullptr,svc.put()));
        winrt::check_hresult(CoSetProxyBlanket(svc.get(),RPC_C_AUTHN_WINNT,RPC_C_AUTHZ_NONE,nullptr,
            RPC_C_AUTHN_LEVEL_CALL,RPC_C_IMP_LEVEL_IMPERSONATE,nullptr,EOAC_NONE));
        auto query=L"SELECT CommandLine FROM Win32_Process WHERE ProcessId="+std::to_wstring(pid);
        winrt::com_ptr<IEnumWbemClassObject> rows;
        winrt::check_hresult(svc->ExecQuery(_bstr_t(L"WQL"),_bstr_t(query.c_str()),
            WBEM_FLAG_FORWARD_ONLY|WBEM_FLAG_RETURN_IMMEDIATELY,nullptr,rows.put()));
        winrt::com_ptr<IWbemClassObject> row;
        ULONG count=0;
        if(rows->Next(1500,1,row.put(),&count)!=S_OK || count!=1)return false;
        _variant_t cmd;
        winrt::check_hresult(row->Get(L"CommandLine",0,&cmd,nullptr,nullptr));
        if(cmd.vt!=VT_BSTR || !cmd.bstrVal)return false;
        int argc=0;
        auto args=CommandLineToArgvW(cmd.bstrVal,&argc);
        struct Free {LPWSTR* p;~Free(){LocalFree(p);}} free{args};
        if(!args || argc!=6 || wcscmp(args[1],L"-NoLogo") || wcscmp(args[2],L"-NoProfile") ||
            wcscmp(args[3],L"-NonInteractive") || wcscmp(args[4],L"-EncodedCommand"))return false;
        BYTE hash[32];DWORD bytes=sizeof(hash);
        if(!CryptHashCertificate2(L"SHA256",0,nullptr,reinterpret_cast<BYTE*>(args[5]),
            static_cast<DWORD>(wcslen(args[5])*sizeof(wchar_t)),hash,&bytes) || bytes!=sizeof(hash))return false;
        return memcmp(hash,ParentCommandHash,sizeof(hash))==0;
    }
    bool connect(std::wstring_view name,std::wstring_view nonce,std::wstring_view pid_text) {
        if(!hex(name,32) || !hex(nonce,64) || pid_text.empty() || pid_text.size()>10 ||
            pid_text.find_first_not_of(L"0123456789")!=pid_text.npos)return false;
        auto pid=std::stoul(std::wstring(pid_text));
        server.attach(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION|SYNCHRONIZE,FALSE,pid));
        if(!server || !same_owner(server.get()))return false;
        wchar_t system[MAX_PATH];
        auto len=GetSystemDirectoryW(system,MAX_PATH);
        if(!len || len>=MAX_PATH)return false;
        std::wstring expected=std::wstring(system)+L"\\WindowsPowerShell\\v1.0\\powershell.exe";
        wchar_t image[32768];DWORD size=32768;
        if(!QueryFullProcessImageNameW(server.get(),0,image,&size) || _wcsicmp(image,expected.c_str()))return false;
        auto path=L"\\\\.\\pipe\\DenwaMate-"+std::wstring(name);
        auto h=CreateFileW(path.c_str(),GENERIC_READ|GENERIC_WRITE,0,nullptr,OPEN_EXISTING,
            SECURITY_SQOS_PRESENT|SECURITY_IDENTIFICATION,nullptr);
        if(h==INVALID_HANDLE_VALUE)return false;
        pipe.attach(h);
        ULONG peer=0;
        DWORD mode=PIPE_NOWAIT;
        if(!GetNamedPipeServerProcessId(h,&peer) || peer!=pid)return false;
        // WMI's connect can outlive the handshake deadline. No phone objects
        // exist here; a late lookup cannot authorize this worker.
        std::packaged_task<bool()> check([pid]{
            winrt::init_apartment(winrt::apartment_type::multi_threaded);
            struct Apartment {~Apartment(){winrt::uninit_apartment();}} apartment;
            return product_invocation(pid);
        });
        auto result=check.get_future();
        std::thread(std::move(check)).detach();
        if(result.wait_for(std::chrono::seconds(3))!=std::future_status::ready || !result.get() ||
            WaitForSingleObject(server.get(),0)!=WAIT_TIMEOUT ||
            !SetNamedPipeHandleState(h,&mode,nullptr,nullptr))return false;
        std::array<char,64> proof;
        std::transform(nonce.begin(),nonce.end(),proof.begin(),[](wchar_t c){return static_cast<char>(c);});
        DWORD n=0;
        if(!WriteFile(h,proof.data(),64,&n,nullptr) || n!=64)return false;
        auto until=GetTickCount64()+4500;
        while(GetTickCount64()<until && WaitForSingleObject(server.get(),0)==WAIT_TIMEOUT){
            char reply=0;
            if(ReadFile(h,&reply,1,&n,nullptr))return n==1 && reply=='Y';
            if(GetLastError()!=ERROR_NO_DATA)return false;
            Sleep(1);
        }
        return false;
    }
};
}
