#pragma once
#include "call_input.hpp"
#include "closing.hpp"
#include "phone_call.hpp"
#include <cstdio>
#include <exception>
#include <fcntl.h>
#include <io.h>
#include <set>
#include <string>

namespace denwamate::phone {
// The normal link borrows the authenticated local endpoint and its live owner.
class WorkerLink {
    HANDLE in_,out_,owner_;
    bool stopped_=false,accepted_=false,ready_=false,stop_received_=false;
    bool announced_=false,decided_=false;
    std::string played_;
    static double tick(){return GetTickCount64()/1000.;}
    bool owner_live(){return !owner_ || WaitForSingleObject(owner_,0)==WAIT_TIMEOUT;}
    bool write(void const* p,DWORD n){
        DWORD wrote=0;
        if(!owner_live() || !WriteFile(out_,p,n,&wrote,nullptr)||wrote!=n){stopped_=true;return false;}
        return true;
    }
    bool read(void* p,DWORD n,DWORD timeout=50){
        if(owner_){
            auto until=GetTickCount64()+timeout;
            auto bytes=static_cast<BYTE*>(p);
            while(n && GetTickCount64()<until && owner_live()){
                DWORD got=0;
                if(ReadFile(in_,bytes,n,&got,nullptr) && got){bytes+=got;n-=got;continue;}
                if(GetLastError()!=ERROR_NO_DATA)break;
                Sleep(1);
            }
            if(n)stopped_=true;
            return n==0;
        }
        DWORD got=0;
        if(!ReadFile(in_,p,n,&got,nullptr)||got!=n){stopped_=true;return false;}
        return true;
    }
    bool available(DWORD& n){
        if(!owner_live() || !PeekNamedPipe(in_,nullptr,0,nullptr,&n,nullptr)){stopped_=true;return false;}
        return true;
    }
public:
    WorkerLink(HANDLE input,HANDLE output,HANDLE owner):in_(input),out_(output),owner_(owner){}
    // Recovery-only terminal detail. No message text, identifiers or authority.
    // Failure to deliver this optional detail never changes the native exit.
    void recovery_error(int code,int32_t hresult) noexcept{
        std::array<unsigned char,6> packet{'D',static_cast<unsigned char>(code)};
        auto value=static_cast<uint32_t>(hresult);
        for(unsigned i=0;i<4;++i)packet[i+2]=static_cast<unsigned char>(value>>(8*i));
        (void)write(packet.data(),static_cast<DWORD>(packet.size()));
    }
    // Numeric pre-admission detail only; never carries identifiers or authority.
    unsigned char failure_stage=0;
    std::optional<int32_t> failure_hresult;
    unsigned char failure_kind=0,failure_reason=0;
    std::optional<int32_t> failure_status,failure_direction,failure_operation;
    std::optional<uint32_t> failure_rows,failure_nonended;
    // Post-acceptance, pre-output detail. Fixed literals and numbers only.
    std::optional<int32_t> media_seen,media_audio;
    std::string media_step,media_status;
    uint32_t media_error=0;
    void reset_failure(unsigned char stage){
        failure_stage=stage;failure_kind=0;failure_reason=0;
        failure_hresult.reset();failure_status.reset();failure_direction.reset();
        failure_operation.reset();failure_rows.reset();failure_nonended.reset();
    }
    Scan reject_scan(unsigned char reason){failure_kind=2;failure_reason=reason;return Scan::unsafe;}
    bool owner_connected(){
        DWORD pending=0;
        return !owner_ || (owner_live() && PeekNamedPipe(in_,nullptr,0,nullptr,&pending,nullptr));
    }
    // Retain the accepted WinRT object through owned registration cleanup.
    // An empty active-call enumeration alone cannot attest its final state.
    std::function<bool()> accepted_ended{};
    // Supplied by the registration owner; binds settle_call to the answered call.
    std::function<void(calls::PhoneLine const&,calls::PhoneCall const&,winrt::hstring const&)> bind_call{};
    // Set once this worker's call is answered. For that retained call only:
    // after a failed reception it observes the call and never ends it; after
    // the played closing it ends the call.
    std::function<HangUp(bool failed)> settle_call{};
    // Set only while an unadmitted retained call still needs an observed Ended.
    // Cleanup must not acquire new observation authority after owner stop.
    bool unadmitted_end_pending=false;
    OutputEffects output_effects{};
    // Phone audio accounting for the media outcome: counts only, no audio.
    // sent/refused: 20 ms caller frames written to WSL or not; age: the oldest
    // frame (first sample to write); played/expired: AI frames from WSL
    // (expired: dropped as older than the 200 ms expiry).
    uint64_t frames_sent=0,frames_refused=0,frame_age_max_ms=0,output_played=0,output_expired=0;
    // trimmed: quiet AI frames skipped to keep the delay down; age: the longest
    // a played AI frame waited since the reception produced it.
    uint64_t output_trimmed=0,output_age_max_ms=0;
    bool handshake(){
        DWORD nonblocking=PIPE_NOWAIT;
        if(GetFileType(in_)!=FILE_TYPE_PIPE || GetFileType(out_)!=FILE_TYPE_PIPE ||
           !SetNamedPipeHandleState(out_,&nonblocking,nullptr,nullptr) || !write("H",1))return false;
        char cmd{};
        if(!read(&cmd,1,5000)||cmd!='P')return false;
        std::array<unsigned char,9> p{'T'};double t=tick();
        memcpy(p.data()+1,&t,8);return write(p.data(),9);
    }
    bool receive_binding(std::string& token){
        std::array<char,65> packet{};
        if(!read(packet.data(),static_cast<DWORD>(packet.size()),5000) || packet[0]!='J')return false;
        for(size_t i=1;i<packet.size();++i)
            if(!((packet[i]>='0' && packet[i]<='9') || (packet[i]>='a' && packet[i]<='f')))return false;
        token.assign(packet.data()+1,packet.size()-1);
        return true;
    }
    bool retention_ready(){
        if(!standby_current() || !write("V",1))return false;
        auto until=GetTickCount64()+5000;
        while(GetTickCount64()<until){
            DWORD n=0;if(!available(n))return false;
            if(n){
                char cmd=0;if(!read(&cmd,1))return false;
                if(cmd=='V')return true;
                stopped_=true;stop_received_=cmd=='S';return false;
            }
            Sleep(5);
        }
        return false;
    }
    bool standby_current(){
        if(stopped_)return false;
        DWORD n=0;
        if(!available(n))return false;
        if(!n)return true;
        char cmd=0;stop_received_=read(&cmd,1)&&cmd=='S';
        stopped_=true;return false;
    }
    bool accepted(){
        if(accepted_||!standby_current())return false;
        if(!write("I",1))return false;
        announced_=true;
        // Wait for the admitted reception before opening either phone pin.
        auto until=GetTickCount64()+12000;
        while(GetTickCount64()<until){
            DWORD n=0;if(!available(n))return false;
            if(n){char cmd{};if(!read(&cmd,1))return false;
                if(cmd=='G'){accepted_=true;return true;}
                stopped_=true;stop_received_=cmd=='S';return false;}
            Sleep(5);
        }
        stopped_=true;return false;
    }
    bool no_admission(){return !accepted_ && standby_current() && write("N",1);}
    // Optional numeric reason for an unanswered skip; precedes N only.
    bool skip_detail(unsigned char reason,unsigned char route,unsigned char seen){
        std::array<unsigned char,4> p{'Y',reason,route,seen};
        return !accepted_ && standby_current() && write(p.data(),4);
    }
    bool idle_route(bool available){return !accepted_ && standby_current() && write(available?"W":"Q",1);}
    bool idle_waiting(){return !accepted_ && standby_current() && write("B",1);}
    // Only before media is ready, when no framed audio or closing packets can
    // precede the parent's S. EOF and any other command remain unconfirmed.
    bool failure_stop(){
        if(stop_received_ || stopped_ || ready_ || !standby_current())return false;
        if(output_effects.normal_duration && accepted_){
            std::array<unsigned char,62> packet{'M',1,failure_stage,
                static_cast<unsigned char>((failure_hresult?1:0)|(media_seen?2:0)|(media_audio?4:0))};
            auto hr=static_cast<uint32_t>(failure_hresult.value_or(0));
            for(unsigned i=0;i<4;++i)packet[4+i]=static_cast<unsigned char>(hr>>(8*i));
            packet[8]=static_cast<unsigned char>(media_seen.value_or(0));
            packet[9]=static_cast<unsigned char>(media_audio.value_or(0));
            for(unsigned i=0;i<4;++i)packet[10+i]=static_cast<unsigned char>(media_error>>(8*i));
            for(size_t i=0;i<24 && i<media_step.size();++i)packet[14+i]=static_cast<unsigned char>(media_step[i]&0x7f);
            for(size_t i=0;i<24 && i<media_status.size();++i)packet[38+i]=static_cast<unsigned char>(media_status[i]&0x7f);
            if(!write(packet.data(),static_cast<DWORD>(packet.size())))return true;
        }
        if(output_effects.normal_duration && !accepted_ && failure_stage){
            // Versioned, numeric-only detail. Unknown fields stay absent, not zero observations.
            unsigned char flags=static_cast<unsigned char>((failure_hresult?1:0)|(failure_status?2:0)|
                (failure_rows?4:0)|(failure_nonended?8:0)|(failure_direction?16:0)|(failure_operation?32:0));
            std::array<unsigned char,30> packet{'Z',1,failure_stage,failure_kind,failure_reason,flags};
            std::array<uint32_t,6> values{static_cast<uint32_t>(failure_hresult.value_or(0)),
                static_cast<uint32_t>(failure_status.value_or(0)),failure_rows.value_or(0),
                failure_nonended.value_or(0),static_cast<uint32_t>(failure_direction.value_or(0)),
                static_cast<uint32_t>(failure_operation.value_or(0))};
            for(unsigned field=0;field<values.size();++field)
                for(unsigned byte=0;byte<4;++byte)packet[6+4*field+byte]=static_cast<unsigned char>(values[field]>>(8*byte));
            if(!write(packet.data(),static_cast<DWORD>(packet.size())))return true;
        }
        if(!write("X",1))return true;
        auto until=GetTickCount64()+2000;
        while(GetTickCount64()<until && standby_current())Sleep(5);
        return true;
    }
    bool output_ready(){
        if(stopped_||!accepted_||ready_)return false;
        ready_=write("R",1);return ready_;
    }
    // After R: keep the pipe until WSL's own S, so an ended call is finished
    // by the WSL reception (history/closing) rather than by worker exit.
    bool await_stop(uint64_t ms){
        if(stop_received_)return true;
        if(!ready_)return false;
        auto until=GetTickCount64()+ms;
        while(GetTickCount64()<until && owner_live()){
            DWORD n=0,got=0;char first=0;
            if(!PeekNamedPipe(in_,&first,1,&got,&n,nullptr))return false;
            if(!n){Sleep(5);continue;}
            // Read a command only once all of it has arrived (a pipe may
            // deliver a frame in parts); a partial read is not a failure.
            const DWORD need=first=='A'?329:(first=='F'||first=='C')?33:1;
            if(n<need){Sleep(2);continue;}
            char cmd{};
            if(!read(&cmd,1))return false;
            if(cmd=='S'){stopped_=true;stop_received_=true;return true;}
            if(cmd=='A'){std::array<char,328> skip{};if(!read(skip.data(),328))return false;continue;}
            if(cmd=='F'||cmd=='C'){std::array<char,32> skip{};if(!read(skip.data(),32))return false;continue;}
            stopped_=true;return false;
        }
        return false;
    }
    // After R only: why the native media session ended. Fixed literals and counts.
    void media_outcome(hf_incoming::media::Result const& r,uint64_t elapsed_ms) noexcept{
        if(!ready_ || !output_effects.normal_duration)return;
        std::array<unsigned char,149> p{'O',5,
            static_cast<unsigned char>(media_seen.value_or(0)),static_cast<unsigned char>(media_audio.value_or(0)),0};
        auto put=[&](size_t at,uint64_t v){
            auto x=static_cast<uint32_t>((std::min)(v,uint64_t{0xffffffffu}));
            for(unsigned i=0;i<4;++i)p[at+i]=static_cast<unsigned char>(x>>(8*i));};
        put(5,r.numeric_error);put(9,r.read_completed);put(13,r.write_completed);
        put(17,r.received_samples);put(21,elapsed_ms);
        std::string step=r.stage?r.stage:"",status=r.status?r.status:"";
        for(size_t i=0;i<24 && i<step.size();++i)p[25+i]=static_cast<unsigned char>(step[i]&0x7f);
        for(size_t i=0;i<24 && i<status.size();++i)p[49+i]=static_cast<unsigned char>(status[i]&0x7f);
        // v2 profile: loop count and milliseconds spent waiting / in hooks.
        put(73,r.loops);put(77,r.wait_us/1000);put(81,r.auth_us/1000);
        put(85,r.receive_hook_us/1000);put(89,r.render_hook_us/1000);
        // v3: stream-only interval and successfully completed local PCM bytes.
        // Empty refills / polling gaps do not assert a hardware underrun.
        put(93,r.write_completed_bytes);put(97,r.stream_ms);
        put(101,r.write_empty_refills);put(105,r.write_poll_gap_max_us/1000);
        // v4: where caller audio could be lost on this PC, and AI frames dropped here.
        put(109,r.read_gap_max_us/1000);put(113,r.read_late);
        put(117,frames_sent);put(121,frames_refused);put(125,frame_age_max_ms);
        put(129,output_played);put(133,output_expired);
        // v5: quiet AI frames skipped, AI frames still unread in the pipe now
        // (they arrived after the phone audio stopped), and the longest wait.
        DWORD queued=0;
        if(!PeekNamedPipe(in_,nullptr,0,nullptr,&queued,nullptr))queued=0;
        put(137,output_trimmed);put(141,queued/329);put(145,output_age_max_ms);
        DWORD wrote=0;
        if(!owner_live())return;
        (void)WriteFile(out_,p.data(),static_cast<DWORD>(p.size()),&wrote,nullptr);
    }
    bool capture(double first,CallInput::Frame const& f){
        const double now=tick();
        if(!ready_||stopped_||!std::isfinite(first)||first>now||now-first>.2){++frames_refused;return false;}
        frame_age_max_ms=(std::max)(frame_age_max_ms,static_cast<uint64_t>((now-first)*1000));
        std::array<unsigned char,329> p{'A'};
        memcpy(p.data()+1,&first,8);memcpy(p.data()+9,f.data(),320);
        if(!write(p.data(),329)){++frames_refused;return false;}
        ++frames_sent;return true;
    }
    // The phone's render pin takes the AI's voice slower than real time: 30 ms
    // of PCM per 35 ms on every measured call (85.6-86.1% of the stream), while
    // WSL sends 50 frames a second. A larger queue only delays the loss, so the
    // voice is shortened where it is quiet: while a frame has waited longer
    // than OutputTargetDelay since the reception produced it, quiet frames
    // (silence between words and while the AI listens) are skipped. Voiced
    // frames are played until the 200 ms expiry. On the 12/07 14:15 call the
    // AI frames that arrived while the pins ran were 1401; 1205 played (86%).
    static constexpr double OutputTargetDelay=.06;
    static constexpr int OutputQuietLevel=64;
    static bool quiet(CallInput::Frame const& f){
        for(auto s:f)if(s>OutputQuietLevel || s<-OutputQuietLevel)return false;
        return true;
    }
    template<class Closing> Reply pull(CallInput::Frame& f,Closing closing){
        // A skipped frame is followed by the next one, not by silence: one
        // skipped frame per render packet took fewer frames than WSL sends.
        for(;;){
            if(!ready_||stopped_)return Reply::stopped;
            DWORD n=0;
            if(!available(n))return Reply::stopped;
            if(!n)return Reply::empty;
            char cmd{};
            if(!read(&cmd,1))return Reply::stopped;
            if(cmd=='S'){stopped_=true;stop_received_=true;return Reply::stopped;}
            if(cmd=='F'||cmd=='C'){
                char token[32];
                if((!owner_ && n<33)||!read(token,32)||!closing(cmd,std::string(token,32)))stopped_=true;
                return stopped_?Reply::stopped:Reply::empty;
            }
            double expiry=0;
            if(cmd!='A'||(!owner_ && n<329)||!read(&expiry,8)||!read(f.data(),320)||!std::isfinite(expiry)){
                stopped_=true;return Reply::stopped;
            }
            double t=tick();
            if(expiry<t || expiry>t+.201){++output_expired;continue;}
            // Time since the reception produced the frame (its expiry minus 200 ms).
            const double waited=(std::max)(0.,t-(expiry-.2));
            if(waited>OutputTargetDelay && quiet(f)){++output_trimmed;continue;}
            output_age_max_ms=(std::max)(output_age_max_ms,static_cast<uint64_t>(waited*1000));
            ++output_played;
            return Reply::available;
        }
    }
    bool closing_result(char state,std::string const& token){
        if(!ready_ || stopped_ || token.size()!=32 || std::string("BDIE").find(state)==std::string::npos)return false;
        std::array<char,34> p{'K',state};memcpy(p.data()+2,token.data(),32);
        played_.clear();
        if(!write(p.data(),34))return false;
        if(state=='D')played_=token;
        return true;
    }
    bool stopped()const{return stopped_;}
    bool current(){
        if(!ready_)return standby_current();
        DWORD n=0;char first=0;DWORD got=0;
        if(stopped_ || !owner_live() || !PeekNamedPipe(in_,&first,1,&got,&n,nullptr)){stopped_=true;return false;}
        if(got && first=='S'){stop_received_=read(&first,1);stopped_=true;return false;}
        return true;
    }
    bool stop_received()const{return stop_received_;}
    // The owner's single decision after S for an answered call: E+token (finish
    // after the played closing), U (the reception failed) or N. Silence, a
    // closed pipe or anything else leaves the call alone.
    enum class AfterStop { none, closing, failed };
    AfterStop take_after_stop(){
        if(announced_ && !accepted_ && !stop_received_){
            // This worker stopped waiting for the reception before its S came.
            auto until=GetTickCount64()+10000;
            while(GetTickCount64()<until){
                DWORD n=0;if(!available(n))break;
                if(!n){Sleep(5);continue;}
                char tag=0;
                if(!read(&tag,1))break;
                if(tag=='G')continue; // Too late to attach.
                stop_received_=tag=='S';break;
            }
        }
        if(!stop_received_ || !announced_ || decided_)return AfterStop::none;
        decided_=true; // single use, including failure
        std::string expected;expected.swap(played_);
        auto until=GetTickCount64()+10000;
        while(GetTickCount64()<until){
            DWORD n=0;if(!available(n))break;
            if(!n){Sleep(5);continue;}
            char tag=0;
            if(!read(&tag,1))break;
            if(tag=='U')return AfterStop::failed;
            if(tag!='E' || !accepted_ || !ready_ || expected.empty())break;
            char token[32]{};
            if(!read(token,32,1000) || std::string(token,32)!=expected)break;
            return AfterStop::closing;
        }
        return AfterStop::none;
    }
    // After the media pins are released. A failed reception reports what
    // happened to its call; the pipe may already be gone.
    void settle(bool media_released) noexcept{
        try{
            auto decision=take_after_stop();
            if(decision==AfterStop::none || !settle_call)return;
            const bool failed=decision==AfterStop::failed;
            if(!failed && !media_released)return;
            auto result=settle_call(failed);
            if(!failed)return;
            std::array<unsigned char,2> p{'U',static_cast<unsigned char>(result)};
            (void)write(p.data(),2);
        }catch(...){}
    }
};

// Invoke only on a retained call owned by the waiting worker. No external
// readiness is announced until media::Open confirms both phone pins running.
template<class Current,class Await,class Closing>
hf_incoming::media::Result exchange_call(RetainedCall& call, WorkerLink& link,
        Current current,Await& await,Closing closing) {
    if(!current() || !link.accepted())return hf_incoming::media::Run({},{});
    call.observe=[&link](int seen,int audio){
        if(seen>=0)link.media_seen=seen;
        if(audio>=0)link.media_audio=audio;
    };
    const auto media_started=GetTickCount64();
    auto result=call.media([&]{return !link.stopped() && current();},await,
        CallInput::TimedDeliver([&](double stamp,auto const& f){return link.capture(stamp,f);}),
        [&](auto& f){return link.pull(f,closing);},[&]{return link.output_ready();},link.output_effects);
    link.media_step=result.stage?result.stage:"";
    link.media_status=result.status?result.status:"";
    link.media_error=result.numeric_error;
    // At a far-side hang-up the audio route can flip to the phone before the
    // status reaches Ended. Re-observe briefly so a hang-up is not a fault.
    if(link.media_seen.value_or(0)!=3){
        auto until=GetTickCount64()+1500;
        while(GetTickCount64()<until){
            try{
                auto seen=call.snapshot(await);
                if(seen==Seen::ended){link.media_seen=3;break;}
                if(seen!=Seen::talking)break;
            }catch(...){break;}
            Sleep(100);
        }
    }
    link.media_outcome(result,GetTickCount64()-media_started);
    // Bounded: WSL saves/ends the reception, then sends S (relay allows 55 s).
    (void)link.await_stop(30000);
    return result;
}

template<class Current,class Await> struct NormalNative {
    calls::PhoneLine line;
    winrt::hstring target;
    winrt::guid line_id;
    WorkerLink& link;
    Current& bound;
    Await& await;
    calls::PhoneCall candidate{nullptr};
    winrt::hstring id;
    std::unique_ptr<RetainedCall> retained;
    uint64_t first_seen=0;
    std::set<winrt::hstring> passed_ids;
    uint64_t information_wait_ms=3000;
    std::exception_ptr information_error;
    uint32_t information_rows=0;

    bool current(){return link.standby_current() && bound();}
    uint64_t now(){return GetTickCount64();}
    void sleep(unsigned ms){Sleep(ms);}
    Scan scan(){
        link.reset_failure(11);
        auto operation=line.GetAllActivePhoneCallsAsync();
        link.failure_stage=22;
        auto result=await(operation);
        link.failure_stage=12;
        auto operation_status=result.OperationStatus();
        link.failure_operation=static_cast<int32_t>(operation_status);
        if(operation_status!=calls::PhoneLineOperationStatus::Succeeded)return link.reject_scan(1);
        candidate=nullptr;
        bool busy=false;
        link.failure_stage=19;
        auto rows=result.AllActivePhoneCalls();
        if(!rows)return link.reject_scan(9);
        link.failure_stage=20;
        const auto count=rows.Size();
        link.failure_rows=count;link.failure_nonended=0;
        // Same Size/GetAt path as the SDK range-for. Stop at the same first refusal.
        for(uint32_t index=0;index<count;++index){
            link.failure_stage=21;
            auto c=rows.GetAt(index);
            if(!c)return link.reject_scan(2);
            link.failure_stage=16;
            auto status=c.Status();
            link.failure_status=static_cast<int32_t>(status);
            // Rows come from this exact line. An Ended row is never admitted, and
            // its metadata may already be gone (the user's finished outgoing call).
            if(status==calls::PhoneCallStatus::Ended)continue;
            ++*link.failure_nonended;
            // Any active non-Incoming call (e.g. the user's own outgoing call) is
            // the user's; never answer while it exists, but keep standby alive.
            if(status!=calls::PhoneCallStatus::Incoming){busy=true;continue;}
            if(candidate)return link.reject_scan(4);
            candidate=c;
            first_seen=now();
        }
        if(busy){candidate=nullptr;link.reset_failure(3);return Scan::busy;}
        if(!candidate){link.reset_failure(3);return Scan::idle;}
        if(!current())return Scan::unsafe;
        link.failure_stage=17;
        id=candidate.CallId();
        if(id.empty())return link.reject_scan(5);
        if(passed_ids.count(id))return link.reject_scan(6);
        if(!current())return Scan::unsafe;
        link.failure_stage=16;
        auto status=candidate.Status();
        link.failure_status=static_cast<int32_t>(status);
        if(status!=calls::PhoneCallStatus::Incoming)return link.reject_scan(7);
        if(!current())return Scan::unsafe;
        calls::PhoneCallInfo info{nullptr};
        link.failure_stage=14;
        try {info=candidate.GetPhoneCallInfo();}
        catch(winrt::hresult_error const& error){
            // This read alone may be deferred, after one exact Incoming ID was
            // identified. No other API error becomes retryable or means idle.
            if(error.code()!=HRESULT_FROM_WIN32(ERROR_NOT_FOUND))throw;
            information_error=std::current_exception();
            information_rows=count;
            if(!current() || information_expired())throw;
            return Scan::direction_pending;
        }
        if(!current())return Scan::unsafe;
        link.failure_stage=15;
        if(info.LineId()!=line_id)return link.reject_scan(3);
        link.failure_stage=18;
        auto direction=info.CallDirection();
        link.failure_direction=static_cast<int32_t>(direction);
        switch(direction){
            case calls::PhoneCallDirection::Incoming:link.reset_failure(3);return Scan::incoming;
            case calls::PhoneCallDirection::Unknown:link.reset_failure(3);return Scan::direction_pending;
            default:return link.reject_scan(8);
        }
    }
    [[noreturn]] void information_failed(){
        // Restore the first failed observation, not a later/empty enumeration.
        link.reset_failure(14);
        link.failure_status=static_cast<int32_t>(calls::PhoneCallStatus::Incoming);
        link.failure_operation=static_cast<int32_t>(calls::PhoneLineOperationStatus::Succeeded);
        link.failure_rows=information_rows;link.failure_nonended=1;
        std::rethrow_exception(information_error);
    }
    bool information_expired(){
        const auto at=now();
        return at<first_seen || at-first_seen>=information_wait_ms;
    }
    void information_current(){
        if(!current())throw WaitRevoked{};
        if(information_expired())information_failed();
    }
    Seen information_rejected(unsigned char reason){
        link.reject_scan(reason);return Seen::changed;
    }
    Seen information_state(calls::PhoneCall const& call){
        information_current();
        link.failure_stage=17;
        if(!call || call.CallId()!=id)return Seen::changed;
        information_current();
        link.failure_stage=16;
        auto status=call.Status();
        link.failure_status=static_cast<int32_t>(status);
        if(status!=calls::PhoneCallStatus::Incoming)return information_rejected(7);
        information_current();
        link.failure_stage=14;
        calls::PhoneCallInfo info{nullptr};
        try {info=call.GetPhoneCallInfo();}
        catch(winrt::hresult_error const& error){
            if(error.code()!=HRESULT_FROM_WIN32(ERROR_NOT_FOUND))throw;
            information_current();return Seen::unknown;
        }
        information_current();
        if(!info)return Seen::changed;
        link.failure_stage=15;
        if(info.LineId()!=line_id)return information_rejected(3);
        information_current();
        link.failure_stage=18;
        const auto direction=info.CallDirection();
        link.failure_direction=static_cast<int32_t>(direction);
        information_current();
        if(direction==calls::PhoneCallDirection::Incoming)return Seen::ringing;
        if(direction==calls::PhoneCallDirection::Unknown)return Seen::unknown;
        return information_rejected(8);
    }
    Scan resolve_information(){
        // Includes the initial scan. Missing metadata and Unknown direction
        // share this one deadline/budget; neither can restart or extend it.
        for(unsigned observations=1;observations<30;++observations){
            information_current();
            sleep(100);
            information_current();
            Await read{[&]{return current() && !information_expired();}};
            link.reset_failure(11);
            auto operation=line.GetAllActivePhoneCallsAsync();
            link.failure_stage=22;
            calls::PhoneCallsResult result{nullptr};
            try {result=read(operation);}
            catch(WaitRevoked const&){
                if(current() && information_expired())information_failed();
                throw;
            }
            // Completed-but-late results can never authorize admission.
            information_current();
            link.failure_stage=12;
            auto operation_status=result.OperationStatus();
            link.failure_operation=static_cast<int32_t>(operation_status);
            if(operation_status!=calls::PhoneLineOperationStatus::Succeeded)return link.reject_scan(1);
            information_current();
            link.failure_stage=19;
            auto rows=result.AllActivePhoneCalls();
            if(!rows)return link.reject_scan(9);
            information_current();
            link.failure_stage=20;
            const auto count=rows.Size();
            link.failure_rows=count;link.failure_nonended=0;
            calls::PhoneCall active{nullptr};
            for(uint32_t index=0;index<count;++index){
                information_current();
                link.failure_stage=21;
                auto row=rows.GetAt(index);
                if(!row)return link.reject_scan(2);
                information_current();
                link.failure_stage=16;
                auto status=row.Status();
                link.failure_status=static_cast<int32_t>(status);
                information_current();
                if(status==calls::PhoneCallStatus::Ended)continue;
                ++*link.failure_nonended;
                if(active)return link.reject_scan(4);
                if(status!=calls::PhoneCallStatus::Incoming)return link.reject_scan(7);
                link.failure_stage=17;
                if(row.CallId()!=id)return Scan::unsafe;
                active=row;
            }
            // An empty list is not proof of call end. Never restart this
            // pending window for a different ID or on a later standby scan.
            if(!active)return Scan::unsafe;
            auto held=information_state(candidate);
            if(held==Seen::changed)return Scan::unsafe;
            auto fresh=information_state(active);
            if(fresh==Seen::changed)return Scan::unsafe;
            information_current();
            if(held==Seen::ringing && fresh==Seen::ringing){
                link.reset_failure(3);return Scan::incoming;
            }
        }
        information_failed();
    }
    // Only Unknown direction on a positively identified Incoming-status call is pending.
    Seen direction_state(calls::PhoneCall const& call){
        if(!call || call.CallId()!=id)return Seen::changed;
        auto info=call.GetPhoneCallInfo();
        auto direction=info.CallDirection();
        if(info.LineId()!=line_id || (direction!=calls::PhoneCallDirection::Incoming &&
           direction!=calls::PhoneCallDirection::Unknown))return Seen::changed;
        switch(call.Status()){
            case calls::PhoneCallStatus::Incoming:
                return direction==calls::PhoneCallDirection::Incoming?Seen::ringing:Seen::unknown;
            case calls::PhoneCallStatus::Talking:return Seen::talking;
            case calls::PhoneCallStatus::Ended:return Seen::ended;
            default:return Seen::changed;
        }
    }
    Seen direction_view(calls::PhoneCallsResult const& result){
        if(!current() || result.OperationStatus()!=calls::PhoneLineOperationStatus::Succeeded)return Seen::changed;
        auto rows=result.AllActivePhoneCalls();
        auto held=direction_state(candidate);
        if(!rows)return Seen::changed;
        calls::PhoneCall active{nullptr};
        for(auto const& row:rows){
            if(!row)return Seen::changed;
            if(row.Status()==calls::PhoneCallStatus::Ended)continue;
            if(row.GetPhoneCallInfo().LineId()!=line_id)return Seen::changed;
            if(active || row.CallId()!=id)return Seen::changed;
            active=row;
        }
        if(!active)return held==Seen::ended?Seen::ended:Seen::changed;
        auto fresh=direction_state(active);
        if(fresh==held)return held;
        // The line view and retained object can publish direction at different times.
        if((held==Seen::unknown && fresh==Seen::ringing) ||
           (held==Seen::ringing && fresh==Seen::unknown))return Seen::unknown;
        return Seen::changed;
    }
    Scan resolve_direction(){
        if(information_error)return resolve_information();
        link.failure_stage=4;
        const auto until=first_seen+3000;
        unsigned observations=1;
        bool passed=false;
        while(current()){
            sleep(100);
            if(!current())break;
            if(observations>=30 || now()>=until)passed=true;
            bool expired_during_read=false;
            Await read{[&]{
                if(!current())return false;
                expired_during_read=!passed && now()>=until;
                return !expired_during_read;
            }};
            auto op=line.GetAllActivePhoneCallsAsync();
            calls::PhoneCallsResult result{nullptr};
            try {result=read(op);}
            catch(WaitRevoked const&){
                if(!expired_during_read || !current())throw;
                // The existing bounded await has drained the operation. A late
                // completed result can disqualify this call, never admit it.
                passed=true;
                using winrt::Windows::Foundation::AsyncStatus;
                if(op.Status()==AsyncStatus::Canceled)continue;
                if(op.Status()!=AsyncStatus::Completed)throw;
                result=op.GetResults();
            }
            auto state=direction_view(result);
            if(!current() || state==Seen::changed)break;
            if(state==Seen::ended){
                passed_ids.insert(id);
                return Scan::idle;
            }
            if(!passed){
                ++observations;
                if(state==Seen::talking || now()>=until)passed=true;
                else if(state==Seen::ringing)return Scan::incoming;
            }
        }
        return Scan::unsafe;
    }
    Route route(){return transport_route(target);}
    bool announce(Route r){return r==Route::can?link.idle_route(true):link.idle_waiting();}
    bool retain(uint64_t wait_ms){
        link.failure_stage=5;
        // scan()/resolve_*() return incoming only after this candidate's own
        // metadata showed this exact line and Incoming direction.
        retained=std::make_unique<RetainedCall>(line,candidate,target,wait_ms,id,first_seen,true);
        retained->stage=[this](unsigned char value){link.failure_stage=value;};
        return true;
    }
    Progress advance(){
        link.failure_stage=6;
        if(retained->accept_due([&]{return current();},await))return Progress::accepted;
        if(!retained->retired_without_accept())return Progress::waiting;
        if(retained->skipped_before_accept())return Progress::skipped;
        if(retained->withdrawn_before_accept())return Progress::withdrawn;
        return Progress::unsafe;
    }
    void end_pending(){link.unadmitted_end_pending=true;}
    Seen retained_snapshot(){return retained->snapshot(await);}
    bool same_ended(){
        // Line/direction were verified when this call ID was retained.
        return line.Id()==line_id && line.Transport()==calls::PhoneLineTransport::Bluetooth &&
            line.TransportDeviceId()==target && !id.empty() && candidate.CallId()==id &&
            candidate.Status()==calls::PhoneCallStatus::Ended;
    }
    void end_observed(){link.unadmitted_end_pending=false;}
    bool no_admission(){
        if(retained && !link.skip_detail(retained->skipped_before_accept()?1:retained->withdrawn_before_accept()?2:3,
            retained->route_code(),retained->seen_code()))return false;
        return link.no_admission();
    }
    bool stop_received(){return link.stop_received();}
};

template<class Current,class Await,class Closing>
hf_incoming::media::Result normal_standby(calls::PhoneLine const& line,winrt::hstring const& target,
        uint64_t wait_ms,WorkerLink& link,Current current,Await& await,Closing closing) {
    auto rejected=[] {return hf_incoming::media::Run({},{});};
    if(!line || target.empty() || !wait_ms || !current())return rejected();
    auto line_id=line.Id();
    auto bound=[&]{return current() && line.Id()==line_id &&
        line.Transport()==calls::PhoneLineTransport::Bluetooth && line.TransportDeviceId()==target;};
    NormalNative<decltype(bound),Await> native{line,target,line_id,link,bound,await};
    native.information_wait_ms=wait_ms<3000?wait_ms:3000;
    auto result=run_normal_standby(native,wait_ms);
    if(result==NormalOutcome::not_admitted || result==NormalOutcome::idle_stopped){
        // No media handles exist on either path. The registration owner still
        // has to verify idle, release its own lease and clear its own journal.
        hf_incoming::media::Result skipped{};
        skipped.status=result==NormalOutcome::idle_stopped?"standby-stopped":"not-admitted";
        skipped.cleanup_confirmed=true;return skipped;
    }
    if(result!=NormalOutcome::admitted)return rejected();
    auto candidate=native.candidate;
    auto id=native.id;
    // Line/direction were verified at retention; an Ended call's metadata may be gone.
    link.accepted_ended=[candidate,line,target,line_id,id]{
        return !id.empty() && candidate.CallId()==id && line.Id()==line_id &&
            line.Transport()==calls::PhoneLineTransport::Bluetooth && line.TransportDeviceId()==target &&
            candidate.Status()==calls::PhoneCallStatus::Ended;
    };
    // Only the accepted-call end guard may replace the pending end guard.
    link.unadmitted_end_pending=false;
    if(link.bind_call)link.bind_call(line,candidate,id);
    return exchange_call(*native.retained,link,bound,await,closing);
}

// Only the registration owner may supply the line and target. Do not adopt
// a call already present at start (including a ringing or talking call).
template<class Current,class Await,class Closing>
hf_incoming::media::Result standby(calls::PhoneLine const& line,winrt::hstring const& target,
        uint64_t wait_ms, WorkerLink& link,Current current,Await& await,Closing closing) {
    if(link.output_effects.normal_duration)return normal_standby(line,target,wait_ms,link,current,await,closing);
    auto rejected=[] {return hf_incoming::media::Run({},{});};
    if(!line || target.empty() || !wait_ms || !current())return rejected();
    auto line_id=line.Id();
    auto bound=[&]{return current() && line.Id()==line_id &&
        line.Transport()==calls::PhoneLineTransport::Bluetooth && line.TransportDeviceId()==target;};
    auto waiting=[&]{return link.standby_current() && bound();};
    bool seen_idle=false;
    while(waiting()){
        auto result=await(line.GetAllActivePhoneCallsAsync());
        if(result.OperationStatus()!=calls::PhoneLineOperationStatus::Succeeded || !waiting())return rejected();
        calls::PhoneCall candidate{nullptr};
        for(auto const& c:result.AllActivePhoneCalls()){
            if(!c || c.GetPhoneCallInfo().LineId()!=line_id)return rejected();
            if(c.Status()==calls::PhoneCallStatus::Ended)continue;
            if(candidate)return rejected();
            candidate=c;
        }
        if(!candidate){
            if(!seen_idle){
                auto transport=calls::PhoneLineTransportDevice::FromId(target);
                if(!transport || transport.DeviceId()!=target || !transport.IsRegistered() || !waiting())return rejected();
                bool routable=transport.AudioRoutingStatus()==calls::TransportDeviceAudioRoutingStatus::CanRouteToLocalDevice;
                if(!link.idle_route(routable))return rejected();
                if(!routable){
                    auto until=GetTickCount64()+2000;
                    while(GetTickCount64()<until && link.standby_current())Sleep(5);
                    return rejected(); // cleanup still requires fresh exact idle and explicit S
                }
            }
            seen_idle=true;Sleep(100);continue;
        }
        if(!seen_idle || candidate.Status()!=calls::PhoneCallStatus::Incoming ||
            candidate.GetPhoneCallInfo().CallDirection()!=calls::PhoneCallDirection::Incoming)return rejected();
        RetainedCall retained(line,candidate,target,wait_ms,candidate.CallId(),GetTickCount64());
        while(waiting() && !retained.retired_without_accept()){
            if(retained.accept_due(waiting,await)){
                auto id=candidate.CallId();
                link.accepted_ended=[candidate,line,target,line_id,id]{
                    auto info=candidate.GetPhoneCallInfo();
                    return !id.empty() && candidate.CallId()==id && line.Id()==line_id &&
                        line.Transport()==calls::PhoneLineTransport::Bluetooth && line.TransportDeviceId()==target &&
                        info.LineId()==line_id && info.CallDirection()==calls::PhoneCallDirection::Incoming &&
                        candidate.Status()==calls::PhoneCallStatus::Ended;
                };
                if(link.bind_call)link.bind_call(line,candidate,id);
                return exchange_call(retained,link,bound,await,closing);
            }
            Sleep(50);
        }
        // No acceptance or attachment; do not recycle this pending generation.
        if(retained.withdrawn_before_accept() && waiting()){
            // Do not tear down the registration under a person's conversation.
            for(;;){
                if(!waiting())return rejected();
                auto seen=retained.snapshot(await);
                if(seen==Seen::ended && candidate.Status()==calls::PhoneCallStatus::Ended)break;
                if(seen!=Seen::talking)return rejected();
                Sleep(100);
            }
            if(!waiting() || !link.no_admission())return rejected();
            auto until=GetTickCount64()+2000;
            while(GetTickCount64()<until && link.standby_current())Sleep(5);
            if(link.stop_received()){
                hf_incoming::media::Result skipped{};
                skipped.status="not-admitted";skipped.cleanup_confirmed=true;return skipped;
            }
        }
        return rejected();
    }
    return rejected();
}
}
