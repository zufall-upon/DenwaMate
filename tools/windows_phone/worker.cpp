#include <comdef.h>
#include "registration.hpp"
#include "closing.hpp"
#include <cstring>
#include <fstream>
#include <winrt/Windows.ApplicationModel.h>
#include <winrt/Windows.Storage.h>
#include <sddl.h>
#include <aclapi.h>
#include <wincrypt.h>
#include <appmodel.h>
#include <filesystem>
#include <optional>
#include <tlhelp32.h>
#include <commctrl.h>
#include "activation_pipe.hpp"
#pragma comment(lib,"comctl32.lib")
#pragma comment(linker,"/manifestdependency:\"type='win32' name='Microsoft.Windows.Common-Controls' version='6.0.0.0' processorArchitecture='*' publicKeyToken='6595b64144ccf1df' language='*'\"")

namespace phone=denwamate::phone;
namespace fs=std::filesystem;
namespace devices=winrt::Windows::Devices::Enumeration;

// A named namespace keeps the MSVC RTTI in this pinned release independent
// of the absolute source checkout path.
namespace denwamate::worker {
struct Denied {};
using winrt::Windows::Foundation::AsyncStatus;
struct Bounded {
    std::function<bool()> allowed;
    template<class Op> auto operator()(Op const& op) const -> decltype(op.GetResults()){
        // The transport connection took more than 20s on this host. All
        // operations still observe owner cancellation every poll.
        auto until=GetTickCount64()+45000;
        bool revoked=false;
        while(op.Status()==AsyncStatus::Started && GetTickCount64()<until){
            if(!allowed()){revoked=true;break;}
            Sleep(10);
        }
        if(op.Status()==AsyncStatus::Started){
            bool owner_cancel=revoked && GetTickCount64()<until;
            op.Cancel();until=GetTickCount64()+2000;
            while(op.Status()==AsyncStatus::Started && GetTickCount64()<until)Sleep(10);
            auto status=op.Status();
            if(status==AsyncStatus::Started)ExitProcess(6); // unresolved journal remains
            if(owner_cancel && GetTickCount64()<until &&
               (status==AsyncStatus::Canceled || status==AsyncStatus::Completed))throw phone::WaitRevoked{};
            throw Denied{};
        }
        if(op.Status()!=AsyncStatus::Completed || GetTickCount64()>=until)throw Denied{};
        if(revoked || !allowed())throw phone::WaitRevoked{};
        return op.GetResults();
    }
};
bool confirm_target(phone::WorkerLink& link,std::wstring const& notice,bool release=false){
    struct Prompt {phone::WorkerLink& owner; ULONGLONG end;};
    Prompt prompt{link,GetTickCount64()+120000};
    TASKDIALOGCONFIG dialog{};dialog.cbSize=sizeof(dialog);
    dialog.dwFlags=TDF_CALLBACK_TIMER | TDF_ALLOW_DIALOG_CANCELLATION;
    dialog.dwCommonButtons=TDCBF_YES_BUTTON|TDCBF_NO_BUTTON;
    TASKDIALOG_BUTTON choices[]={{IDYES,L"解除する"},{IDNO,L"キャンセル"}};
    if(release){
        dialog.dwCommonButtons=0;
        dialog.cButtons=ARRAYSIZE(choices);dialog.pButtons=choices;
        dialog.pszMainInstruction=L"未完了の受付を片付けますか？";
    }
    dialog.nDefaultButton=IDNO;dialog.pszWindowTitle=L"DenwaMate";
    dialog.pszContent=notice.c_str();dialog.lpCallbackData=reinterpret_cast<LONG_PTR>(&prompt);
    dialog.pfCallback=[](HWND w,UINT event,WPARAM,LPARAM,LONG_PTR context)->HRESULT{
        auto& p=*reinterpret_cast<Prompt*>(context);
        if(event==TDN_TIMER && (!p.owner.standby_current() || GetTickCount64()>=p.end))
            PostMessageW(w,TDM_CLICK_BUTTON,IDNO,0);
        return S_OK;
    };
    int answer=IDNO;
    return SUCCEEDED(TaskDialogIndirect(&dialog,&answer,nullptr,nullptr)) && answer==IDYES &&
        GetTickCount64()<prompt.end && link.standby_current();
}

// The answered call as end_retained_call observes it. Line and direction of
// this call ID were verified when it was retained.
template<class Owned> struct RetainedPhoneCall{
    phone::calls::PhoneLine line;
    phone::calls::PhoneCall call;
    winrt::hstring id,target;
    Owned& owner;
    Bounded& await;
    bool owned(){return owner() && line.Transport()==phone::calls::PhoneLineTransport::Bluetooth &&
        line.TransportDeviceId()==target && !id.empty() && call.CallId()==id;}
    phone::CallState state(){
        switch(call.Status()){
            case phone::calls::PhoneCallStatus::Talking:return phone::CallState::talking;
            case phone::calls::PhoneCallStatus::Held:return phone::CallState::held;
            case phone::calls::PhoneCallStatus::Ended:return phone::CallState::ended;
            default:return phone::CallState::other;
        }
    }
    bool audio_local(){return call.AudioDevice()==phone::calls::PhoneCallAudioDevice::LocalDevice;}
    bool ended_shortly(){
        const auto until=GetTickCount64()+1500;
        while(owner() && GetTickCount64()<until){
            if(state()==phone::CallState::ended)return true;
            Sleep(50);
        }
        return state()==phone::CallState::ended;
    }
    bool active_calls(unsigned& same,unsigned& others){
        auto rows=await(line.GetAllActivePhoneCallsAsync());
        if(rows.OperationStatus()!=phone::calls::PhoneLineOperationStatus::Succeeded)return false;
        for(auto const& c:rows.AllActivePhoneCalls()){
            if(!c)return false;
            if(c.Status()==phone::calls::PhoneCallStatus::Ended)continue;
            if(c.CallId()!=id)++others;
            else if(c.Status()==phone::calls::PhoneCallStatus::Talking)++same;
            else return false;
        }
        return true;
    }
    bool end(){return await(call.EndAsync())==phone::calls::PhoneCallOperationStatus::Succeeded;}
    bool wait_ended(){
        while(owner() && state()!=phone::CallState::ended)Sleep(10);
        return state()==phone::CallState::ended;
    }
};

std::wstring medium_user(){
    HANDLE raw=nullptr;
    winrt::check_bool(OpenProcessToken(GetCurrentProcess(),TOKEN_QUERY,&raw));
    winrt::handle token(raw);
    auto info=[&](TOKEN_INFORMATION_CLASS kind){
        DWORD size=0;GetTokenInformation(raw,kind,nullptr,0,&size);
        if(!size || size>65536)throw Denied{};
        std::vector<BYTE> buf(size);
        winrt::check_bool(GetTokenInformation(raw,kind,buf.data(),size,&size));
        return buf;
    };
    auto elevation=info(TokenElevation),session=info(TokenSessionId),integrity=info(TokenIntegrityLevel);
    auto sid=reinterpret_cast<TOKEN_MANDATORY_LABEL*>(integrity.data())->Label.Sid;
    if(!IsValidSid(sid)||!*GetSidSubAuthorityCount(sid)||
       *GetSidSubAuthority(sid,*GetSidSubAuthorityCount(sid)-1)!=SECURITY_MANDATORY_MEDIUM_RID||
       reinterpret_cast<TOKEN_ELEVATION*>(elevation.data())->TokenIsElevated||
       *reinterpret_cast<DWORD*>(session.data())!=WTSGetActiveConsoleSessionId())throw Denied{};
    auto user=info(TokenUser);
    LPWSTR value=nullptr;
    winrt::check_bool(ConvertSidToStringSidW(reinterpret_cast<TOKEN_USER*>(user.data())->User.Sid,&value));
    struct Free{LPWSTR p;~Free(){LocalFree(p);}} free{value};
    return value;
}

// Create-new + no sharing. Only a positively released or untouched lease can
// remove its own journal via the held handle. A crash keeps the journal.
struct Journal{
    struct OpenError {DWORD code;};
    winrt::handle h;
    explicit Journal(fs::path const& path,SECURITY_ATTRIBUTES* security=nullptr):
        h(CreateFileW(path.c_str(),GENERIC_WRITE|DELETE|(security?READ_CONTROL:0),0,security,
        CREATE_NEW,FILE_FLAG_WRITE_THROUGH|FILE_FLAG_OPEN_REPARSE_POINT,nullptr)){
        if(h.get()==INVALID_HANDLE_VALUE){
            auto error=GetLastError();(void)h.detach();throw OpenError{error};
        }
        if(!h)throw Denied{};
    }
    bool append_bytes(void const* data,DWORD size){
        DWORD n=0;
        return WriteFile(h.get(),data,size,&n,nullptr) && n==size && FlushFileBuffers(h.get());
    }
    bool append(char const* msg){
        std::string data=std::string(msg)+"\n";
        return append_bytes(data.data(),static_cast<DWORD>(data.size()));
    }
    bool clear(){FILE_DISPOSITION_INFO f{TRUE};return SetFileInformationByHandle(
        h.get(),FileDispositionInfo,&f,sizeof(f))!=FALSE;}
};

std::wstring current_app_id(){
    UINT32 length=0;
    if(GetCurrentApplicationUserModelId(&length,nullptr)!=ERROR_INSUFFICIENT_BUFFER ||
       length<2 || length>1024)throw Denied{};
    std::vector<wchar_t> app(length);
    if(GetCurrentApplicationUserModelId(&length,app.data())!=ERROR_SUCCESS)throw Denied{};
    return app.data();
}

// A normal run keeps a separate encrypted history; the legacy journal and its
// deletion rules remain unchanged. Each encrypted frame repeats the binding;
// absent, incomplete or unreadable frames leave subsequent states unknown.
// These records are evidence to compare, not authority to adopt a registration
// or to infer an idle line.
struct RetainedRecord{
    fs::path directory,record_path;
    winrt::handle held_directory;
    std::unique_ptr<Journal> file;
    std::wstring user,family,full,app,token;
    winrt::hstring target;

    static bool owner_and_acl(HANDLE handle,PSID expected,bool file_acl){
        PSID owner=nullptr;PACL dacl=nullptr;PSECURITY_DESCRIPTOR descriptor=nullptr;
        if(GetSecurityInfo(handle,SE_FILE_OBJECT,OWNER_SECURITY_INFORMATION |
            (file_acl?DACL_SECURITY_INFORMATION:0),&owner,nullptr,file_acl?&dacl:nullptr,
            nullptr,&descriptor)!=ERROR_SUCCESS)return false;
        struct Free{PSECURITY_DESCRIPTOR p;~Free(){LocalFree(p);}} free{descriptor};
        if(!owner || !EqualSid(owner,expected))return false;
        if(!file_acl)return true;
        SECURITY_DESCRIPTOR_CONTROL control=0;DWORD revision=0;
        if(!dacl || !GetSecurityDescriptorControl(descriptor,&control,&revision) ||
           !(control&SE_DACL_PROTECTED) || dacl->AceCount!=1)return false;
        void* raw=nullptr;
        if(!GetAce(dacl,0,&raw))return false;
        auto ace=static_cast<ACCESS_ALLOWED_ACE*>(raw);
        return ace->Header.AceType==ACCESS_ALLOWED_ACE_TYPE && ace->Header.AceFlags==0 &&
            (ace->Mask&FILE_ALL_ACCESS)==FILE_ALL_ACCESS && EqualSid(&ace->SidStart,expected);
    }
    static bool directory_info(HANDLE h,BY_HANDLE_FILE_INFORMATION& info){
        return GetFileInformationByHandle(h,&info) &&
            (info.dwFileAttributes&FILE_ATTRIBUTE_DIRECTORY) &&
            !(info.dwFileAttributes&FILE_ATTRIBUTE_REPARSE_POINT);
    }
    RetainedRecord(fs::path const& dir,std::wstring const& user_id):
        directory(dir),held_directory(CreateFileW(dir.c_str(),FILE_READ_ATTRIBUTES|READ_CONTROL,
            FILE_SHARE_READ|FILE_SHARE_WRITE,nullptr,OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS|FILE_FLAG_OPEN_REPARSE_POINT,nullptr)),
         user(user_id){
        if(held_directory.get()==INVALID_HANDLE_VALUE){(void)held_directory.detach();throw Denied{};}
        if(!held_directory)throw Denied{};
        PSID sid=nullptr;
        if(!ConvertStringSidToSidW(user.c_str(),&sid))throw Denied{};
        struct FreeSid{PSID p;~FreeSid(){LocalFree(p);}} free_sid{sid};
        BY_HANDLE_FILE_INFORMATION info{};
        if(!directory_info(held_directory.get(),info) || !owner_and_acl(held_directory.get(),sid,false))
            throw Denied{};
    }
    std::unique_ptr<Journal> create_private(fs::path const& path)const{
        auto sddl=L"O:"+user+L"D:P(A;;FA;;;"+user+L")";
        PSECURITY_DESCRIPTOR descriptor=nullptr;
        if(!ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.c_str(),SDDL_REVISION_1,
            &descriptor,nullptr))throw Denied{};
        struct FreeDescriptor{PSECURITY_DESCRIPTOR p;~FreeDescriptor(){LocalFree(p);}} free_sd{descriptor};
        SECURITY_ATTRIBUTES security{sizeof(security),descriptor,FALSE};
        return std::make_unique<Journal>(path,&security);
    }
    RetainedRecord(fs::path const& dir,winrt::hstring const& target_id,std::wstring const& user_id,
                   std::wstring const& family_id,std::wstring const& full_id,std::wstring const& app_id,
                   std::string const& binding):RetainedRecord(dir,user_id){
        target=target_id;family=family_id;full=full_id;app=app_id;token.assign(binding.begin(),binding.end());
        FILETIME now{};GetSystemTimeAsFileTime(&now);
        ULARGE_INTEGER stamp{};stamp.LowPart=now.dwLowDateTime;stamp.HighPart=now.dwHighDateTime;
        auto name=L"phone-record-"+std::to_wstring(stamp.QuadPart)+L"-"+
            std::to_wstring(GetCurrentProcessId())+L".bin";
        record_path=directory/name;
        file=create_private(record_path);
        if(!owned_file(file->h.get(),true))throw Denied{};
    }
    bool owned_file(HANDLE raw,bool check_acl)const{
        PSID sid=nullptr;
        if(!ConvertStringSidToSidW(user.c_str(),&sid))return false;
        bool owned=owner_and_acl(raw,sid,check_acl);
        LocalFree(sid);
        return owned;
    }
    bool same_directory()const{
        winrt::handle current(CreateFileW(directory.c_str(),FILE_READ_ATTRIBUTES,FILE_SHARE_READ|FILE_SHARE_WRITE,
            nullptr,OPEN_EXISTING,FILE_FLAG_BACKUP_SEMANTICS|FILE_FLAG_OPEN_REPARSE_POINT,nullptr));
        if(current.get()==INVALID_HANDLE_VALUE){(void)current.detach();return false;}
        BY_HANDLE_FILE_INFORMATION a{},b{};
        return current && directory_info(held_directory.get(),a) && directory_info(current.get(),b) &&
            a.dwVolumeSerialNumber==b.dwVolumeSerialNumber && a.nFileIndexHigh==b.nFileIndexHigh &&
            a.nFileIndexLow==b.nFileIndexLow;
    }
    winrt::handle hold_prior_journal(fs::path const& path)const{
        // Same fixed name and share mask as every registration owner, including
        // older binaries. No write/delete access and no reading of prior events.
        if(!same_directory())return {};
        HANDLE raw=CreateFileW(path.c_str(),GENERIC_READ|READ_CONTROL,0,nullptr,OPEN_EXISTING,
            FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
        if(raw==INVALID_HANDLE_VALUE)return {};
        winrt::handle held(raw);
        BY_HANDLE_FILE_INFORMATION info{};
        if(GetFileType(raw)!=FILE_TYPE_DISK || !GetFileInformationByHandle(raw,&info) ||
           (info.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)) ||
           info.nNumberOfLinks!=1)return {};
        if(!owned_file(raw,false) || !same_directory())return {};
        return held;
    }
    bool append(char const* event){
        std::wstring tag;
        for(auto p=event;*p;++p)tag.push_back(static_cast<wchar_t>(*p));
        std::array<std::wstring_view,8> fields{L"DenwaMatePhoneRecord/1",token,
            std::wstring_view(target.c_str(),target.size()),user,family,full,app,tag};
        std::vector<BYTE> plain;
        struct Wipe{std::vector<BYTE>& p;~Wipe(){if(!p.empty())SecureZeroMemory(p.data(),p.size());}} wipe{plain};
        for(auto value:fields){
            if(value.empty() || value.size()>8192)return false;
            auto n=static_cast<uint32_t>(value.size());
            for(unsigned shift=0;shift<32;shift+=8)plain.push_back(static_cast<BYTE>(n>>shift));
            auto first=reinterpret_cast<BYTE const*>(value.data());
            plain.insert(plain.end(),first,first+value.size()*sizeof(wchar_t));
        }
        DATA_BLOB input{static_cast<DWORD>(plain.size()),plain.data()},output{};
        if(!CryptProtectData(&input,nullptr,nullptr,nullptr,nullptr,CRYPTPROTECT_UI_FORBIDDEN,&output))return false;
        struct FreeBlob{BYTE* p;~FreeBlob(){LocalFree(p);}} free_blob{output.pbData};
        if(!output.pbData || !output.cbData || output.cbData>1048576)return false;
        std::vector<BYTE> frame{'D','M','P','1'};
        for(unsigned shift=0;shift<32;shift+=8)frame.push_back(static_cast<BYTE>(output.cbData>>shift));
        frame.insert(frame.end(),output.pbData,output.pbData+output.cbData);
        return file->append_bytes(frame.data(),static_cast<DWORD>(frame.size()));
    }
};
bool no_other_worker(std::wstring const& family){
    // Called AFTER excluding new owners at the fixed file. Also exclude a
    // previous worker still alive in teardown after releasing its file handle.
    HANDLE raw=CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS,0);
    if(raw==INVALID_HANDLE_VALUE)return false;
    winrt::handle snapshot(raw);
    PROCESSENTRY32W row{};row.dwSize=sizeof(row);
    if(!Process32FirstW(raw,&row))return false;
    do{
        if(row.th32ProcessID==GetCurrentProcessId())continue;
        if(_wcsicmp(row.szExeFile,L"inspect.exe") &&
           _wcsicmp(row.szExeFile,L"DenwaMateNativeIncomingAO.exe"))continue;
        winrt::handle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,row.th32ProcessID));
        if(!process)return false;
        wchar_t name[PACKAGE_FAMILY_NAME_MAX_LENGTH+1];UINT32 size=ARRAYSIZE(name);
        auto result=GetPackageFamilyName(process.get(),&size,name);
        if(result==APPMODEL_ERROR_NO_PACKAGE)continue;
        if(result!=ERROR_SUCCESS || !_wcsicmp(name,family.c_str()))return false;
    }while(Process32NextW(raw,&row));
    return GetLastError()==ERROR_NO_MORE_FILES;
}
template<class Calls>
bool ended_calls_only(Calls const& calls,winrt::guid const& line_id){
    if(!calls)return false;
    // Rows come from this exact line. An Ended call's metadata may already be
    // gone (0x80070490), so only its status is read.
    (void)line_id;
    for(auto const& call:calls)if(!call || call.Status()!=phone::calls::PhoneCallStatus::Ended)return false;
    return true;
}
bool idle(phone::calls::PhoneLine const& line,winrt::hstring const& target,Bounded& await){
    if(!line || line.TransportDeviceId()!=target || line.Transport()!=phone::calls::PhoneLineTransport::Bluetooth)
        return false;
    auto q=await(line.GetAllActivePhoneCallsAsync());
    if(q.OperationStatus()!=phone::calls::PhoneLineOperationStatus::Succeeded)return false;
    return ended_calls_only(q.AllActivePhoneCalls(),line.Id());
}

// One authorized incident, not a reader that adopts whichever registration is newest.
constexpr wchar_t FailedRun[]=L"phone-record-134405778034003603-29624.bin";
constexpr wchar_t RefusedRun[]=L"phone-record-134405902882525231-42672.bin";
constexpr wchar_t FailureJournal[]=L"phone-record-134405778034003603-29624.journal";
constexpr wchar_t PriorReleaseReceipt[]=L"release-134405778034003603-29624.receipt";
constexpr wchar_t ReleaseReceipt[]=L"release-authorized-20261202-134405778034003603-29624.receipt";
bool known_history(fs::path const& directory,bool receipt_created){
    std::vector<std::wstring> expected{L"owned-phone-registration.journal",FailedRun,FailureJournal,RefusedRun,PriorReleaseReceipt,
        L"phone-record-134405713648117489-15972.bin",L"phone-record-134405769226019450-26708.bin"};
    if(receipt_created)expected.emplace_back(ReleaseReceipt);
    for(auto const& entry:fs::directory_iterator(directory)){
        auto found=std::find(expected.begin(),expected.end(),entry.path().filename().wstring());
        if(found==expected.end())return false;
        expected.erase(found);
    }
    return expected.empty();
}
std::vector<BYTE> read_held(HANDLE handle,DWORD limit){
    LARGE_INTEGER size{};
    if(!GetFileSizeEx(handle,&size) || size.QuadPart<=0 || size.QuadPart>limit)throw Denied{};
    std::vector<BYTE> bytes(static_cast<size_t>(size.QuadPart));
    DWORD n=0;
    if(!ReadFile(handle,bytes.data(),static_cast<DWORD>(bytes.size()),&n,nullptr) || n!=bytes.size())
        throw Denied{};
    return bytes;
}
constexpr wchar_t BindingEvent[]=L"binding;ownership=unconfirmed;release=unconfirmed";
constexpr std::array<BYTE,32> FailedDigest{0x4e,0x5d,0x43,0x74,0xf0,0x26,0x80,0xfb,
    0xe5,0x33,0x11,0x9b,0x17,0x9f,0x07,0x60,0xb3,0xb0,0x0d,0x34,0x5f,0x63,0x9c,0x8b,
    0xfc,0xd9,0xa0,0x1d,0xf3,0xb3,0x67,0x26};
constexpr std::array<BYTE,32> RefusedDigest{0x2b,0x88,0xad,0x17,0xe2,0xe2,0x37,0x6d,
    0xa1,0x97,0x09,0x01,0x4f,0xfe,0xf2,0x96,0x31,0xc8,0xd3,0xc4,0x7b,0x68,0x17,0x21,
    0x67,0x4a,0xc9,0x00,0x37,0x90,0x44,0x67};
winrt::hstring recorded_target(HANDLE file,std::string const& binding,std::wstring const& user,
    std::wstring const& family,std::wstring const& full,std::wstring const& app,
    std::array<BYTE,32> const& expected,std::initializer_list<std::wstring_view> events){
    auto bytes=read_held(file,65536);
    std::array<BYTE,32> hash{};DWORD size=static_cast<DWORD>(hash.size());
    if(!CryptHashCertificate2(L"SHA256",0,nullptr,bytes.data(),static_cast<DWORD>(bytes.size()),
        hash.data(),&size) || size!=hash.size() || hash!=expected)throw Denied{};
    std::wstring token(binding.begin(),binding.end()),target;
    size_t pos=0;
    for(auto event:events){
        if(bytes.size()-pos<8 || memcmp(bytes.data()+pos,"DMP1",4))throw Denied{};
        DWORD length=0;memcpy(&length,bytes.data()+pos+4,4);pos+=8;
        if(!length || length>bytes.size()-pos)throw Denied{};
        DATA_BLOB input{length,bytes.data()+pos},plain{};
        if(!CryptUnprotectData(&input,nullptr,nullptr,nullptr,nullptr,CRYPTPROTECT_UI_FORBIDDEN,&plain))
            throw Denied{};
        struct Wipe{DATA_BLOB& b;~Wipe(){SecureZeroMemory(b.pbData,b.cbData);LocalFree(b.pbData);}}wipe{plain};
        pos+=length;
        size_t at=0;std::array<std::wstring_view,8> fields;
        for(auto& field:fields){
            if(plain.cbData-at<4)throw Denied{};
            uint32_t n=0;memcpy(&n,plain.pbData+at,4);at+=4;
            if(!n || n>8192 || n>(plain.cbData-at)/sizeof(wchar_t))throw Denied{};
            field={reinterpret_cast<wchar_t const*>(plain.pbData+at),n};at+=n*sizeof(wchar_t);
            if(field.find(L'\0')!=field.npos)throw Denied{};
        }
        if(at!=plain.cbData || fields[0]!=L"DenwaMatePhoneRecord/1" || fields[1]!=token ||
            fields[3]!=user || fields[4]!=family || fields[5]!=full || fields[6]!=app || fields[7]!=event)
            throw Denied{};
        if(target.empty())target=fields[2];else if(target!=fields[2])throw Denied{};
    }
    if(pos!=bytes.size())throw Denied{};
    return winrt::hstring(target);
}

// Private recovery exits only. +100 identifies an exception during the named
// operation, never its message or a device/account identifier.
struct ReleaseFailure{int code;std::optional<int32_t> hresult{};};
int confirm_release(fs::path const& state,phone::WorkerLink& link,std::string const& binding,
                    std::string const& refused_binding,std::wstring const& user,
                    std::wstring const& family,std::wstring const& full){
    auto operation=[](int code,auto action){
        try{return action();}
        catch(ReleaseFailure const&){throw;}
        catch(winrt::hresult_error const& error){
            throw ReleaseFailure{code+100,static_cast<int32_t>(error.code())};
        }
        catch(...){throw ReleaseFailure{code+100};}
    };
    auto history=operation(83,[&]{return RetainedRecord(state,user);});
    auto fixed=operation(84,[&]{return history.hold_prior_journal(state/L"owned-phone-registration.journal");});
    if(!fixed)return 84;
    if(!operation(85,[&]{return known_history(state,false);}))return 85;
    if(!operation(86,[&]{return no_other_worker(family);}))return 86;
    auto prior=operation(87,[&]{return history.hold_prior_journal(state/PriorReleaseReceipt);});
    if(!prior || !operation(88,[&]{return history.owned_file(prior.get(),true);}))return 88;
    auto prior_events=operation(89,[&]{return read_held(prior.get(),1024);});
    if(std::string(prior_events.begin(),prior_events.end())!="confirmed-release-intent\n")return 89;
    auto record=operation(87,[&]{return history.hold_prior_journal(state/FailedRun);});
    auto journal=operation(87,[&]{return history.hold_prior_journal(state/FailureJournal);});
    auto refused=operation(87,[&]{return history.hold_prior_journal(state/RefusedRun);});
    if(!record || !journal || !refused)return 87;
    if(!operation(88,[&]{return history.owned_file(record.get(),true) &&
        history.owned_file(refused.get(),true);}))return 88;
    auto events=operation(89,[&]{return read_held(journal.get(),1024);});
    if(std::string(events.begin(),events.end())!="registration-intent\nregistration-owned\n")return 89;
    auto app=operation(90,[&]{return current_app_id();});
    auto target=operation(90,[&]{return recorded_target(record.get(),binding,user,family,full,app,FailedDigest,
        {BindingEvent,L"registration-intent",L"registration-owned"});});
    // Exit 23 precedes the per-run journal, registration intent and ConnectAsync.
    // This separately held record can corroborate a refusal, never choose the target.
    if(refused_binding==binding || operation(90,[&]{return
       recorded_target(refused.get(),refused_binding,user,family,full,app,RefusedDigest,{BindingEvent});})!=target)
        return 90;
    const auto end=GetTickCount64()+180000;
    auto current=[&]{return GetTickCount64()<end && link.standby_current() && history.same_directory();};
    Bounded await{current};
    if(!operation(91,current))return 91;
    auto entries=operation(92,[&]{return await(devices::DeviceInformation::FindAllAsync(
        phone::calls::PhoneLineTransportDevice::GetDeviceSelector(phone::calls::PhoneLineTransport::Bluetooth)));});
    if(!operation(92,[&]{return entries.Size()==1 && entries.GetAt(0).Id()==target &&
        !entries.GetAt(0).Name().empty();}))return 92;
    auto transport=operation(93,[&]{return phone::calls::PhoneLineTransportDevice::FromId(target);});
    int ownership_reason=91;
    auto owns=[&]{
        ownership_reason=91;if(!operation(91,current))return false;
        ownership_reason=93;
        if(!operation(93,[&]{return transport && transport.DeviceId()==target;}))return false;
        ownership_reason=94;if(!operation(94,[&]{return transport.IsRegistered();}))return false;
        ownership_reason=95;
        return operation(95,[&]{return phone::registration_for(target,user,family)==phone::Registration::ours;});
    };
    if(!owns())return ownership_reason;
    auto line=operation(96,[&]{return phone::owned_line(target,owns,await);});
    if(!line)return 96;
    int idle_reason=97;
    auto no_live_calls=[&]{
        idle_reason=97;
        if(!owns() || !operation(97,[&]{return line.Transport()==phone::calls::PhoneLineTransport::Bluetooth &&
            line.TransportDeviceId()==target;}))return false;
        auto rows=operation(97,[&]{return await(line.GetAllActivePhoneCallsAsync());});
        if(!operation(97,[&]{return rows.OperationStatus()==phone::calls::PhoneLineOperationStatus::Succeeded &&
            rows.AllActivePhoneCalls();}))return false;
        // Only observed Ended calls on this exact line may remain in the list.
        // Lost, unknown values, null rows and other lines never establish idle.
        idle_reason=108;
        if(!operation(108,[&]{return ended_calls_only(rows.AllActivePhoneCalls(),line.Id());}))return false;
        idle_reason=97;return owns();
    };
    if(!no_live_calls())return idle_reason;
    std::wstring notice=L"対象のスマホ："+std::wstring(entries.GetAt(0).Name())+
        L"\n12月2日の新しい許可に基づく、最大1回の解除です。前回の解除は未確認のまま保持します。12月1日14:50の受付に対応する、このスマホ・同じユーザーのDenwaMate登録だけが対象です。"
        L"\n過去の登録と現在の登録が途切れず同じだったことは確認できません。通話・待受は開始しません。";
    if(!operation(99,[&]{return confirm_target(link,notice,true);}))return 32;
    auto eligible=[&](bool created){
        if(!current() || !known_history(state,created) || !no_other_worker(family) || medium_user()!=user ||
            current_app_id()!=app || winrt::Windows::ApplicationModel::Package::Current().Id().FullName()!=full ||
            !owns())return false;
        auto fresh=operation(106,[&]{return phone::owned_line(target,owns,await);});
        if(!fresh || fresh.Id()!=line.Id())throw ReleaseFailure{106};
        line=fresh;
        if(!no_live_calls())throw ReleaseFailure{107};
        return true;
    };
    if(!operation(100,[&]{return eligible(false);}))return 100;
    if(!operation(101,[&]{return link.retention_ready();}))return 101;
    if(!operation(100,[&]{return eligible(false);}))return 100;
    auto receipt=operation(102,[&]{return history.create_private(state/ReleaseReceipt);}); // CREATE_NEW.
    if(!operation(102,[&]{return history.owned_file(receipt->h.get(),true) &&
        receipt->append("confirmed-release-intent");}))return 102;
    if(!operation(103,[&]{return eligible(true) && current();}))return 103;
    operation(104,[&]{transport.UnregisterApp();}); // The only mutating phone operation in this entry.
    if(!operation(105,[&]{return current() && transport.DeviceId()==target && !transport.IsRegistered() &&
        phone::registration_for(target,user,family)==phone::Registration::empty &&
        current() && receipt->append("confirmed-registration-empty");}))return 105;
    return 30;
}
std::vector<int16_t> closing_clip(fs::path const& path){
    // Exact PCM encoding of the repository's packaged prompt. Reject other
    // formats, lengths and trailing chunks instead of playing arbitrary data.
    std::ifstream in(path,std::ios::binary|std::ios::ate);
    constexpr size_t bytes=117310, header=46;
    if(!in || in.tellg()!=static_cast<std::streamoff>(bytes))throw Denied{};
    in.seekg(0);
    std::array<unsigned char,header> h{};
    if(!in.read(reinterpret_cast<char*>(h.data()),header))throw Denied{};
    auto u32=[&](size_t n){uint32_t v;memcpy(&v,h.data()+n,4);return v;};
    auto u16=[&](size_t n){uint16_t v;memcpy(&v,h.data()+n,2);return v;};
    if(memcmp(h.data(),"RIFF",4)||u32(4)!=bytes-8||memcmp(h.data()+8,"WAVEfmt ",8)||
       u32(16)!=18||u16(20)!=1||u16(22)!=1||u32(24)!=8000||u32(28)!=16000||
       u16(32)!=2||u16(34)!=16||u16(36)!=0||memcmp(h.data()+38,"data",4)||u32(42)!=bytes-header)
        throw Denied{};
    std::vector<int16_t> samples((bytes-header)/2);
    if(!in.read(reinterpret_cast<char*>(samples.data()),bytes-header))throw Denied{};
    return samples;
}
}

int wmain(int argc,wchar_t** argv) try {
    using namespace denwamate::worker;
    if(argc==2 && std::wstring_view(argv[1])==L"--check-closing-asset"){
        std::wstring exe(32768,0);
        auto n=GetModuleFileNameW(nullptr,exe.data(),static_cast<DWORD>(exe.size()));
        if(!n || n>=exe.size())return 2;
        exe.resize(n);
        return closing_clip(fs::path(exe).parent_path()/L"Assets"/L"reception-closing.wav").size()==58632?0:3;
    }
    bool inspect=argc==2 && std::wstring_view(argv[1])==L"--check-package";
    bool recover=argc==5 && std::wstring_view(argv[1])==L"--confirm-release";
    bool normal=recover || (argc==7 && std::wstring_view(argv[1])==L"--normal-standby");
    if(!inspect && !normal && (argc!=4 || std::wstring_view(argv[1])!=L"--standby"))return 2;
    std::wstring_view seconds(recover?L"30":inspect?L"1":argv[2]);
    if(seconds.empty() || seconds.size()>2 || seconds.find_first_not_of(L"0123456789")!=seconds.npos)return 2;
    auto wait_seconds=std::stoul(std::wstring(seconds));
    if(wait_seconds<1 || wait_seconds>60)return 2;
    std::wstring_view duration(inspect || recover?L"1":argv[3]);
    if(duration.empty() || duration.size()>(normal?10U:6U) || duration.find_first_not_of(L"0123456789")!=duration.npos)return 2;
    auto stream_value=std::stoull(std::wstring(duration));
    if((!normal && !stream_value) || stream_value>(normal?4294967295ULL:515000ULL))return 2;
    auto stream_ms=static_cast<uint32_t>(stream_value);
    // Never auto-activate on a shell launch or phone notification.
    if(!normal && (GetFileType(GetStdHandle(STD_INPUT_HANDLE))!=FILE_TYPE_PIPE ||
       GetFileType(GetStdHandle(STD_OUTPUT_HANDLE))!=FILE_TYPE_PIPE))return 2;
    winrt::init_apartment(winrt::apartment_type::multi_threaded);
    auto user=medium_user();
    auto package=winrt::Windows::ApplicationModel::Package::Current();
    auto identity=package.Id();
    if(identity.Name()!=WorkerName || identity.Publisher()!=WorkerPublisher)return 2;
    UINT32 length=0;
    if(GetCurrentApplicationUserModelId(&length,nullptr)!=ERROR_INSUFFICIENT_BUFFER ||
       length<2 || length>1024)return 2;
    std::vector<wchar_t> app(length);
    if(GetCurrentApplicationUserModelId(&length,app.data())!=ERROR_SUCCESS ||
       std::wstring_view(app.data())!=std::wstring(identity.FamilyName())+L"!"+WorkerApp)return 2;
    std::wstring image(32768,0);
    auto size=GetModuleFileNameW(nullptr,image.data(),static_cast<DWORD>(image.size()));
    if(!size || size>=image.size())return 2;
    image.resize(size);
    if(!fs::equivalent(fs::path(image),fs::path(package.InstalledLocation().Path().c_str())/L"inspect.exe"))return 2;
    auto state=winrt::Windows::Storage::ApplicationData::Current().LocalFolder().Path();
    auto family=std::wstring(package.Id().FamilyName());
    if(inspect){return std::puts("package-context-ok")>=0?0:2;} // No phone API, device access or file creation.
    phone::ActivationPipe endpoint;
    int pipe_arg=recover?2:4;
    if(normal && !endpoint.connect(argv[pipe_arg],argv[pipe_arg+1],argv[pipe_arg+2]))return 2;
    phone::WorkerLink link(normal?endpoint.pipe.get():GetStdHandle(STD_INPUT_HANDLE),
        normal?endpoint.pipe.get():GetStdHandle(STD_OUTPUT_HANDLE),endpoint.server.get());
    if(recover){
        std::string previous,refused;
        try{if(!link.handshake())return 80;}catch(...){return 180;}
        try{if(!link.receive_binding(previous))return 81;}catch(...){return 181;}
        try{if(!link.receive_binding(refused))return 82;}catch(...){return 182;}
        try{return confirm_release(fs::path(state.c_str()),link,previous,refused,user,family,std::wstring(identity.FullName()));}
        catch(ReleaseFailure const& failure){
            if(failure.hresult)link.recovery_error(failure.code,*failure.hresult);
            return failure.code;
        }
        catch(...){return 33;} // No operation-specific evidence; retain uncertainty.
    }
    phone::ClosingAudio closing(closing_clip(fs::path(image).parent_path()/L"Assets"/L"reception-closing.wav"),
        [&](char s,std::string const& token){return link.closing_result(s,token);});
    link.output_effects={ [&](int16_t* pcm,size_t n){return closing.render(pcm,n);},
        [&]{return closing.completed();},stream_ms,normal };
    if(!link.handshake())return 2;
    std::string binding;
    if(normal && !link.receive_binding(binding))return 2;
    Bounded await{[&]{return link.current();}};
    if(normal && !link.current())return 2;
    auto candidates=await(devices::DeviceInformation::FindAllAsync(
        phone::calls::PhoneLineTransportDevice::GetDeviceSelector(phone::calls::PhoneLineTransport::Bluetooth)));
    // No automatic choice among phones; never query numbers or contacts.
    if(candidates.Size()!=1)return 2;
    auto device=candidates.GetAt(0);
    auto target=device.Id();
    if(target.empty() || device.Name().empty())return 2;
    std::wstring notice=L"今回のスマホ受付を開始しますか？\n対象: "+std::wstring(device.Name())+
        L"\n現在は発着信中でないことを確認してください。本人が先に出た呼には応答しません。終了後は無通話と所有を確認して今回分だけ登録解除します。";
    // Normal standby is already consented in the owning UI. Requiring a
    // person at every disposable worker would prevent unattended reception.
    // The diagnostic route retains its local confirmation unchanged.
    if(!normal && !confirm_target(link,notice))return 2;
    auto transport=phone::calls::PhoneLineTransportDevice::FromId(target);
    if(!transport || transport.DeviceId()!=target || devices::DeviceAccessInformation::CreateFromId(target).CurrentStatus()!=
        devices::DeviceAccessStatus::Allowed)return 2;
    auto full=std::wstring(identity.FullName());
    auto app_id=std::wstring(app.data());
    std::unique_ptr<RetainedRecord> retained;
    if(normal){
        retained=std::make_unique<RetainedRecord>(fs::path(state.c_str()),target,user,family,full,app_id,binding);
        if(!retained->append("binding;ownership=unconfirmed;release=unconfirmed"))return 2;
    }
    auto fixed=fs::path(state.c_str())/L"owned-phone-registration.journal";
    winrt::handle prior_guard;
    std::optional<Journal> journal;
    try {journal.emplace(fixed);}
    catch(Journal::OpenError const& error){
        if(!retained)throw; // Diagnostic mode still requires its own new fixed journal.
        if(error.code==ERROR_SHARING_VIOLATION)return 22;
        if(error.code!=ERROR_FILE_EXISTS && error.code!=ERROR_ALREADY_EXISTS)throw;
        prior_guard=retained->hold_prior_journal(fixed);
        if(!prior_guard || !no_other_worker(family))return 22; // exclusion unconfirmed
        if(!link.standby_current())return 2;
        try{
            if(transport.DeviceId()!=target)return 24;
            auto registration=phone::registration_for(target,user,family);
            const bool registered=transport.IsRegistered();
            if(registration==phone::Registration::occupied)return 23;
            if(!((registered && registration==phone::Registration::ours) ||
                 (!registered && registration==phone::Registration::empty)))return 24;
        }catch(winrt::hresult_error const&){return 24;} // cannot establish ownership
        if(!link.standby_current() || !retained->same_directory())return 2;
        // The old evidence stays locked, unchanged, through this lease's cleanup.
        // Only our own CREATE_NEW journal can be written or cleared below.
        auto run_path=retained->record_path;
        journal.emplace(run_path.replace_extension(L".journal"));
    }
    if(normal && !no_other_worker(family))return 22;
    auto enabled=[&] {return link.current();};
    // One budget covers both idle searches, their async operations, and the
    // release checks, rather than restarting a timeout for every operation.
    ULONGLONG cleanup_until=0;
    auto cleanup=[&]{
        if(!link.stop_received() || !link.owner_connected())return false;
        if(!cleanup_until)cleanup_until=GetTickCount64()+30000;
        return GetTickCount64()<cleanup_until && medium_user()==user &&
            package.Id().FamilyName()==family && GetTickCount64()<cleanup_until;};
    link.bind_call=[&](auto const& line,auto const& call,auto const& id){
        link.settle_call=[&,line,call,id](bool failed){
            const auto deadline=GetTickCount64()+(failed?5000:2500);
            auto owned=[&]{return GetTickCount64()<deadline && cleanup() &&
                transport.DeviceId()==target && transport.IsRegistered() &&
                phone::registration_for(target,user,family)==phone::Registration::ours;};
            Bounded finish_await{owned};
            RetainedPhoneCall<decltype(owned)> retained_call{line,call,id,target,owned,finish_await};
            // A failed reception only observes. The played closing ends the call,
            // with its audio still on this PC. No retry. Exit 20 still requires
            // a separately observed Ended and idle cleanup.
            return failed?phone::observe_failed_call(retained_call):phone::end_retained_call(retained_call);
        };
    };
    bool ended=false;
    auto is_idle=[&]{Bounded cleanup_await{cleanup};
        if(link.unadmitted_end_pending)return false;
        auto line=phone::owned_line(target,cleanup,cleanup_await);
        if(!idle(line,target,cleanup_await))return false;
        if(!link.accepted_ended)return true;
        ended=link.accepted_ended();
        return ended;};
    phone::NativeLeaseBackend<Bounded> backend{transport,target,user,family,await,enabled,is_idle,
        [&](char const* s){
            if(retained && (!retained->same_directory() || medium_user()!=user ||
               winrt::Windows::ApplicationModel::Package::Current().Id().FullName()!=full ||
               current_app_id()!=app_id || transport.DeviceId()!=target))return false;
            if(!journal->append(s) || (retained && !retained->append(s)))return false;
            // Recheck the parent's durable binding after access completes and
            // immediately before the lease's final pre-registration guards.
            return !retained || (std::strcmp(s,"registration-intent")!=0 &&
                std::strcmp(s,"reception-intent")!=0) || link.retention_ready();
        },cleanup,normal,[&]{
            auto current=[&]{return link.standby_current() && medium_user()==user &&
                current_app_id()==app_id && transport.DeviceId()==target &&
                transport.IsRegistered() && phone::registration_for(target,user,family)==phone::Registration::ours;};
            if(!current() || !no_other_worker(family))return false;
            auto line=phone::owned_line(target,current,await);
            return current() && idle(line,target,await) && current();
        }};
    auto out=phone::run_owned_call(backend,await,wait_seconds*1000ULL,
        [&](char cmd,std::string const& token){
            return closing.command(cmd,token);
        },link);
    if(out.lease==phone::LeaseState::released || out.lease==phone::LeaseState::retained ||
       out.lease==phone::LeaseState::fresh ||
       out.lease==phone::LeaseState::skipped){
        if(!journal->clear())return 5;
    }else return 5;
    // A failure before admission may follow W/B. It is distinct from a normal
    // stop and requires no accepted or pending call, a closed reception lease and a
    // cleared journal; a received stop alone is not cleanup evidence.
    if(out.failure_stop_requested &&
       (out.lease==phone::LeaseState::released || out.lease==phone::LeaseState::retained) &&
       out.reception_closed && link.stop_received() &&
       !link.accepted_ended && !link.unadmitted_end_pending)return 21;
    if(out.failure_stop_requested || !out.reception_closed || !link.stop_received() ||
       !out.media.cleanup_confirmed)return 4;
    return ended?20:0; // Private worker result: same accepted call positively ended.
} catch(...) {return 3;}
