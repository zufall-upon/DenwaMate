#pragma once
#include "phone_call.hpp"
#include "worker_link.hpp"
#include <mutex>
#include <winrt/Windows.Devices.Enumeration.h>

namespace denwamate::phone {
enum class Registration { unknown, empty, ours, occupied };
enum class LeaseState { fresh, skipped, intent, owned, connected, removing, released, retained };

// Journal must persist the owner/run-bound intent BEFORE register/unregister.
// An unknown outcome is not a permission to repeat either operation. No
// destructor touches the transport; failed cleanup remains visible to owner.
class TransportLease {
public:
    template<class Backend> bool connect(Backend& b) {
        if(state_!=LeaseState::fresh)return false;
        state_=LeaseState::skipped;
        preserve_=b.preserve_registration;
        if(preserve_ && b.current() && b.registered()){
            if(b.registration()!=Registration::ours || !b.request_access() ||
               !b.current() || !b.registered() || b.registration()!=Registration::ours ||
               !b.startup_idle() || !b.current() || !b.journal("reception-intent") ||
               !b.current() || !b.registered() || b.registration()!=Registration::ours)return false;
            state_=LeaseState::owned;
            if(!b.connect_transport() || !b.current() || !b.registered() ||
               b.registration()!=Registration::ours || !b.startup_idle() || !b.current())return false;
            state_=LeaseState::connected;
            return true;
        }
        if(!b.current() || b.registered() || b.registration()!=Registration::empty ||
           !b.request_access() || !b.current() || b.registered() ||
           b.registration()!=Registration::empty || !b.journal("registration-intent"))return false;
        if(!b.current() || b.registered() || b.registration()!=Registration::empty)return false;
        state_=LeaseState::intent;
        b.register_app();
        if(!b.current() || !b.registered() || b.registration()!=Registration::ours ||
           !b.journal("registration-owned"))return false;
        state_=LeaseState::owned;
        if(!b.current() || !b.connect_transport() || !b.current())return false;
        if(preserve_ && (!b.registered() || b.registration()!=Registration::ours ||
           !b.startup_idle() || !b.current()))return false;
        state_=LeaseState::connected;
        return true;
    }
    template<class Backend> bool release(Backend& b) {
        // An exception from RegisterApp can leave an uncertain effect. An
        // intent alone cannot authorize teardown; require separate recovery.
        if(state_!=LeaseState::connected && state_!=LeaseState::owned)return false;
        if(preserve_){
            if(!b.current() || !b.registered() || b.registration()!=Registration::ours ||
               !b.idle() || !b.current() || !b.journal("reception-stopped-registration-retained"))return false;
            state_=LeaseState::retained;
            return true;
        }
        if(!b.current() || !b.registered() || b.registration()!=Registration::ours ||
           !b.idle() || !b.current() || !b.journal("unregister-intent"))return false;
        state_=LeaseState::removing;
        if(!b.current() || !b.registered() || b.registration()!=Registration::ours || !b.idle() ||
           !b.current())return false;
        b.unregister_app();
        if(!b.current() || b.registered() || b.registration()!=Registration::empty ||
           !b.journal("registration-empty") || !b.current())return false;
        state_=LeaseState::released;
        return true;
    }
    LeaseState state()const{return state_;}
private:
    LeaseState state_=LeaseState::fresh;
    bool preserve_=false;
};

// Classify only the exact registration-property shape observed on Windows.
// No device, package or account identifiers leave this process.
inline Registration registration_value(DEVPROPERTY const& p,std::wstring const& user,std::wstring const& family){
    if(p.Type==DEVPROP_TYPE_EMPTY && p.BufferSize==0)return Registration::empty;
    if(p.Type!=DEVPROP_TYPE_STRING_LIST || !p.Buffer || p.BufferSize<4*sizeof(wchar_t) ||
        p.BufferSize>262144 || p.BufferSize%sizeof(wchar_t) || user.empty() || family.empty())
        return Registration::unknown;
    std::wstring text(p.BufferSize/sizeof(wchar_t),L'\0');
    memcpy(text.data(),p.Buffer,p.BufferSize);
    struct Wipe{std::wstring& s;~Wipe(){SecureZeroMemory(s.data(),s.size()*sizeof(wchar_t));}} wipe{text};
    auto first=text.find(L'\0');
    if(!first || first==text.npos)return Registration::unknown;
    auto second=text.find(L'\0',first+1);
    if(second==text.npos || second==first+1 || second+2!=text.size() || text.back()!=0)
        return Registration::unknown;
    return !_wcsicmp(text.c_str(),user.c_str()) && !_wcsicmp(text.c_str()+first+1,family.c_str())
        ? Registration::ours : Registration::occupied;
}
inline Registration registration_for(winrt::hstring const& target,std::wstring const& user,std::wstring const& family){
    DEVPROPCOMPKEY key{};
    key.Key.fmtid=GUID{0x1b8c421a,0x6f28,0x4fb9,{0x99,0xa8,0x34,0xf0,0x38,0xec,0x31,0xe3}};
    key.Key.pid=2;
    ULONG count=0; DEVPROPERTY const* data=nullptr;
    struct Free{ULONG& n; DEVPROPERTY const*& p;~Free(){if(p)DevFreeObjectProperties(n,p);}} free{count,data};
    auto hr=DevGetObjectProperties(DevObjectTypeDeviceInterface,target.c_str(),0,1,&key,&count,&data);
    if(FAILED(hr)||count!=1||!data||!(data[0].CompKey==key))return Registration::unknown;
    return registration_value(data[0],user,family);
}
template<class Await> struct NativeLeaseBackend {
    calls::PhoneLineTransportDevice transport;
    winrt::hstring target;
    std::wstring user,family;
    Await& await;
    std::function<bool()> current,idle;
    std::function<bool(char const*)> journal;
    std::function<bool()> cleanup_current;
    bool preserve_registration=false;
    std::function<bool()> startup_idle;
    Registration registration(){return transport.DeviceId()==target?registration_for(target,user,family):Registration::unknown;}
    bool registered(){return transport.IsRegistered();}
    bool request_access(){return transport.DeviceId()==target && await(transport.RequestAccessAsync())==
        winrt::Windows::Devices::Enumeration::DeviceAccessStatus::Allowed;}
    void register_app(){transport.RegisterApp();}
    bool connect_transport(){return await(transport.ConnectAsync());}
    void unregister_app(){transport.UnregisterApp();}
};

template<class Current,class Await>
calls::PhoneLine owned_line(winrt::hstring const& target,Current current,Await& await){
    auto store=await(calls::PhoneCallManager::RequestStoreAsync());
    auto watcher=store.RequestLineWatcher();
    struct Observed{std::mutex lock;std::vector<winrt::guid> ids;bool done=false,unknown=false;};
    auto state=std::make_shared<Observed>();
    auto added=watcher.LineAdded(winrt::auto_revoke,[state](auto const&,auto const& event) noexcept{
        try{auto id=event.LineId();std::lock_guard<std::mutex> hold(state->lock);
            if(std::find(state->ids.begin(),state->ids.end(),id)==state->ids.end()){
                if(state->ids.size()>=128)state->unknown=true;else state->ids.push_back(id);
            }
        }catch(...){std::lock_guard<std::mutex> hold(state->lock);state->unknown=true;}
    });
    auto done=watcher.EnumerationCompleted(winrt::auto_revoke,[state](auto const&,auto const&){
        std::lock_guard<std::mutex> hold(state->lock);state->done=true;
    });
    struct Stop{calls::PhoneLineWatcher& w;~Stop(){try{w.Stop();}catch(...){}}}stop{watcher};
    watcher.Start();
    std::vector<winrt::guid> ids;
    const auto end=GetTickCount64()+8000;
    for(;;){
        if(!current()||GetTickCount64()>=end)return nullptr;
        {std::lock_guard<std::mutex> hold(state->lock);if(state->unknown)return nullptr;
         if(state->done){ids=state->ids;break;}}
        Sleep(20);
    }
    calls::PhoneLine line{nullptr};
    for(auto const& id:ids){
        if(!current()||GetTickCount64()>=end)return nullptr;
        auto candidate=await(calls::PhoneLine::FromIdAsync(id));
        if(candidate && candidate.Transport()==calls::PhoneLineTransport::Bluetooth &&
           candidate.TransportDeviceId()==target){
            if(line)return nullptr;
            line=candidate;
        }
    }
    return line;
}

struct WorkerOutcome{
    hf_incoming::media::Result media;
    LeaseState lease=LeaseState::fresh;
    bool reception_closed=false;
    bool failure_stop_requested=false;
};

template<class Backend,class Link>
void recover_owned_call(Backend& backend,TransportLease& lease,Link& link,WorkerOutcome& out){
    if(out.media.process_exit_required)return;
    if(lease.state()==LeaseState::owned || lease.state()==LeaseState::connected){
        // X wakes the parent both before and after W/B or I. A call already
        // accepted by Windows must never qualify for the pre-admission exit 21.
        bool requested=link.failure_stop();
        out.failure_stop_requested=requested && !link.accepted_ended;
        // After S: finish or end only the call this worker answered, before the
        // release below observes whether the line is idle.
        link.settle(out.media.cleanup_confirmed);
    }
    backend.current=backend.cleanup_current;
    try{out.reception_closed=lease.release(backend);}catch(...){}
}

// 'backend' is owned by a session supervisor. Its current/journal/idle
// callbacks must be tied to the user-selected target and this process; idle
// must re-query the exact line. Never interpret exit as a telephone hangup.
template<class Backend,class Await,class Closing>
WorkerOutcome run_owned_call(Backend& backend,Await& await,uint64_t wait_ms,Closing closing,WorkerLink& link){
    WorkerOutcome out;
    if(!wait_ms || !backend.current())return out;
    TransportLease lease;
    try {
        link.failure_stage=1;
        if(lease.connect(backend)){
            link.failure_stage=2;
            auto current=[&]{return backend.current() && backend.registered() &&
                backend.registration()==Registration::ours;};
            auto line=owned_line(backend.target,[&]{return link.standby_current() && current();},await);
            if(line){
                out.media=standby(line,backend.target,wait_ms,link,current,await,closing);
            }
        }
    } catch(winrt::hresult_error const& error){
        link.failure_kind=1;link.failure_reason=0;
        link.failure_hresult=static_cast<int32_t>(error.code());
        out.media.status="worker-operation-unconfirmed";
    } catch(...){link.failure_kind=3;link.failure_reason=0;out.media.status="worker-operation-unconfirmed";}
    recover_owned_call(backend,lease,link,out);
    out.lease=lease.state();
    return out;
}
}
