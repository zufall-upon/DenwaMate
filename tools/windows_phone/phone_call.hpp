#pragma once
#include "normal_standby.hpp"
#include "call_input.hpp"
#include <winrt/Windows.Foundation.Collections.h>
#include <winrt/Windows.ApplicationModel.Calls.h>

namespace denwamate::phone {
namespace calls=winrt::Windows::ApplicationModel::Calls;

inline Route classify_transport_route(calls::TransportDeviceAudioRoutingStatus status) {
    switch(status){
        case calls::TransportDeviceAudioRoutingStatus::CanRouteToLocalDevice: return Route::can;
        case calls::TransportDeviceAudioRoutingStatus::CannotRouteToLocalDevice: return Route::cannot;
        case calls::TransportDeviceAudioRoutingStatus::Unknown: return Route::unknown;
        default: return Route::unsafe;
    }
}

inline Route transport_route(winrt::hstring const& target) {
    auto transport=calls::PhoneLineTransportDevice::FromId(target);
    if(!transport || transport.DeviceId()!=target || !transport.IsRegistered())return Route::unsafe;
    return classify_transport_route(transport.AudioRoutingStatus());
}

// Construct only after an owned registration has resolved a single line.
// Never attach by phone number or infer an idle line from a missing line.
class RetainedCall {
public:
    RetainedCall(calls::PhoneLine const& line,calls::PhoneCall const& call,
        winrt::hstring const& target,uint64_t wait_ms,winrt::hstring const& id,uint64_t first_seen,
        bool info_verified=false):
        line_(line),call_(call),target_(target),id_(id),line_id_(line.Id()),
        admission_(first_seen,wait_ms) {
        // Line and direction of one call ID cannot change; verify them once.
        // info_verified: the caller just read them from this same call object and
        // found this exact line and Incoming direction. Later reads of this
        // metadata can fail (0x80070490) while the call rings.
        if(target_.empty() || id_.empty() || !line_matches() || !call_ || call_.CallId()!=id_)
            throw std::invalid_argument("unconfirmed incoming call");
        if(!info_verified){
            auto info=call_.GetPhoneCallInfo();
            if(info.LineId()!=line_id_ || info.CallDirection()!=calls::PhoneCallDirection::Incoming)
                throw std::invalid_argument("unconfirmed incoming call");
        }
        if(classify(call_)!=Seen::ringing)throw std::invalid_argument("unconfirmed incoming call");
    }
    std::function<void(unsigned char)> stage;
    // Numeric media observations for the failure detail (Seen / PhoneCallAudioDevice).
    std::function<void(int,int)> observe;
    // Windows accepted the request to move this call's audio to this PC.
    std::function<void()> switched;
    void mark(unsigned char value)const{if(stage)stage(value);}
    RetainedCall(RetainedCall const&)=delete;
    RetainedCall& operator=(RetainedCall const&)=delete;
    // Await is supplied by the cancellable worker and must enforce the session deadline.
    template<class Await> Seen snapshot(Await& await) const {
        mark(7);
        if(!line_matches())return Seen::changed;
        auto result=await(line_.GetAllActivePhoneCallsAsync());
        if(result.OperationStatus()!=calls::PhoneLineOperationStatus::Succeeded)return Seen::unknown;
        bool found=false;
        Seen live=Seen::ended;
        for(auto const& c:result.AllActivePhoneCalls()){
            if(!c)return Seen::unknown;
            // Rows come from the exact retained line.
            if(c.Status()==calls::PhoneCallStatus::Ended)continue;
            if(found || c.CallId()!=id_)return Seen::changed;
            found=true;live=classify(c);
        }
        return live;
    }
    template<class Current,class Await> bool accept_due(Current current,Await& await) {
        struct Adapter {
            RetainedCall& call; Current& current_fn; Await& await;
            bool current(){return current_fn();}
            uint64_t now(){return GetTickCount64();}
            Seen snapshot(){return call.snapshot(await);}
            Route route(){call.mark(8);return transport_route(call.target_);}
            Seen retained_state(){call.mark(10);return call.classify(call.call_);}
            bool accept(){call.mark(9);return await(call.call_.AcceptIncomingAsync())==calls::PhoneCallOperationStatus::Succeeded;}
        } adapter{*this,current,await};
        return admission_.accept_due(adapter);
    }
    // Single owner thread. A failed observation cannot resume this session.
    template<class Current,class Await,class Deliver> hf_incoming::media::Result media(Current current,Await& await,
        Deliver deliver,CallOutput::Pull pull,std::function<bool()> ready,OutputEffects effects={}) {
        if(closed_ || !admission_.accepted() || media_used_)return hf_incoming::media::Run({},{});
        media_used_=true;
        auto seen_note=[&](Seen s){if(observe)observe(static_cast<int>(s)+1,-1);};
        auto audio_note=[&]{auto a=call_.AudioDevice();if(observe)observe(-1,static_cast<int>(a)+1);return a;};
        // Bind output to a confirmed local route, never to a default device.
        // Await is cancellable; a failed/late/change reply is not retried.
        mark(30);
        auto until=GetTickCount64()+3000;
        for(;;){
            if(!current() || GetTickCount64()>=until)return hf_incoming::media::Run({},{});
            auto state=snapshot(await);
            seen_note(state);
            if(state==Seen::talking)break;
            if(state!=Seen::ringing){mark(31);return hf_incoming::media::Run({},{});}
            Sleep(25);
        }
        mark(32);
        if(audio_note()!=calls::PhoneCallAudioDevice::LocalDevice) {
            mark(33);
            if(audio_note()!=calls::PhoneCallAudioDevice::RemoteDevice)return hf_incoming::media::Run({},{});
            // No CanRouteToLocalDevice precondition (owner decision); a failed
            // switch below is recorded with its stage.
            mark(35);
            auto talking=classify(call_);
            seen_note(talking);
            if(talking!=Seen::talking || !current())return hf_incoming::media::Run({},{});
            mark(36);
            if(await(call_.ChangeAudioDeviceAsync(calls::PhoneCallAudioDevice::LocalDevice))!=
                    calls::PhoneCallOperationStatus::Succeeded)return hf_incoming::media::Run({},{});
            if(switched)switched();
            mark(37);
            until=GetTickCount64()+3000;
            while(audio_note()!=calls::PhoneCallAudioDevice::LocalDevice){
                if(!current() || GetTickCount64()>=until)return hf_incoming::media::Run({},{});
                auto state=snapshot(await);
                seen_note(state);
                if(state!=Seen::talking)return hf_incoming::media::Run({},{});
                Sleep(25);
            }
        }
        mark(38);
        // Called several times per audio block. current() includes PhoneLine
        // property RPCs, and snapshot() a call-list query; both run at most every
        // 250 ms. WSL stop and pipe loss are still observed per block by
        // capture()/pull() on the owned pipe.
        uint64_t confirmed_at=0;
        bool confirmed=false;
        auto guard=[&]{
            if(closed_)return false;
            if(confirmed && GetTickCount64()-confirmed_at<250)return true;
            try {
                if(current()){
                    auto state=snapshot(await);
                    auto audio=call_.AudioDevice();
                    if(state==Seen::talking && audio==calls::PhoneCallAudioDevice::LocalDevice && current()){
                        confirmed=true;confirmed_at=GetTickCount64();return true;
                    }
                    seen_note(state);
                    if(observe)observe(-1,static_cast<int>(audio)+1);
                }
            }catch(...){}
            closed_=true;return false;
        };
        return duplex_call(std::wstring(target_),guard,std::move(deliver),std::move(pull),std::move(ready),std::move(effects));
    }
    void cancel(){closed_=true;admission_.cancel();}
    bool retired_without_accept()const{return closed_ || admission_.retired_without_accept();}
    bool withdrawn_before_accept()const{return admission_.withdrawn_before_accept();}
    bool skipped_before_accept()const{return admission_.skipped_before_accept();}
    unsigned char route_code()const{return admission_.route_code();}
    unsigned char seen_code()const{return admission_.seen_code();}
private:
    bool can_route() const {
        return transport_route(target_)==Route::can;
    }
    bool line_matches() const {
        return line_ && line_.Id()==line_id_ && line_.Transport()==calls::PhoneLineTransport::Bluetooth &&
            line_.TransportDeviceId()==target_;
    }
    Seen classify(calls::PhoneCall const& c) const {
        // Same verified call ID; line/direction were confirmed at retention.
        if(!c || c.CallId()!=id_)return Seen::changed;
        switch(c.Status()){
            case calls::PhoneCallStatus::Incoming: return Seen::ringing;
            case calls::PhoneCallStatus::Talking: return Seen::talking;
            case calls::PhoneCallStatus::Ended: return Seen::ended;
            default: return Seen::unknown;
        }
    }
    calls::PhoneLine line_;
    calls::PhoneCall call_;
    winrt::hstring target_,id_;
    winrt::guid line_id_;
    Admission admission_;
    bool closed_=false,media_used_=false;
};
}
