#include "call_input.hpp"
#include "worker_link.hpp"
#include "closing.hpp"
#include <cstdio>
#include <fcntl.h>
#include <io.h>

// A synthetic retained call for closing.hpp, the native worker's own decision.
// Variants describe what the phone looks like after the reception stopped.
struct SyntheticCall {
    std::string variant;
    unsigned ends=0,audio_reads=0;
    bool hung_up=false;
    bool owned(){return variant!="not-owned";}
    denwamate::phone::CallState state(){
        using denwamate::phone::CallState;
        if(variant=="throws")throw std::runtime_error("synthetic observation failure");
        if(hung_up || variant=="gone")return CallState::ended;
        if(variant=="held")return CallState::held;
        return variant=="unknown"?CallState::other:CallState::talking;
    }
    bool audio_local(){
        // moves-late: the person moves the audio right after the first check.
        if(variant=="moves-late")return !audio_reads++;
        return variant!="user" && variant!="preready";
    }
    bool ended_shortly(){return false;}
    bool active_calls(unsigned& same,unsigned& others){
        same=state()==denwamate::phone::CallState::talking?1:0;others=variant=="other"?1:0;return true;
    }
    bool end(){++ends;hung_up=true;return true;}
    bool wait_ended(){return hung_up;}
};

// closing.hpp alone: a failed reception never ends a call, whatever is observed;
// the played closing ends only a talking call whose audio is still on this PC.
static int closing_desk(){
    using namespace denwamate::phone;
    struct Row {char const* variant; HangUp failed,closing; unsigned closing_ends;};
    const Row rows[]={
        {"live",HangUp::left_connected,HangUp::ended,1},
        {"preready",HangUp::left_connected,HangUp::taken_over,0},
        {"user",HangUp::left_connected,HangUp::taken_over,0},
        {"moves-late",HangUp::left_connected,HangUp::taken_over,0},
        {"held",HangUp::left_connected,HangUp::taken_over,0},
        {"other",HangUp::left_connected,HangUp::other_call,0},
        {"gone",HangUp::already_ended,HangUp::already_ended,0},
        {"unknown",HangUp::failed,HangUp::failed,0},
        {"throws",HangUp::failed,HangUp::failed,0},
        {"not-owned",HangUp::failed,HangUp::failed,0},
    };
    int bad=0;
    for(auto const& row:rows){
        SyntheticCall failed{row.variant},closing{row.variant};
        const auto seen=observe_failed_call(failed);
        const auto finished=end_retained_call(closing);
        const bool ok=seen==row.failed && !failed.ends && finished==row.closing && closing.ends==row.closing_ends;
        std::printf("%s closing %s: failed reception=%d ends=%u, played closing=%d ends=%u\n",ok?"ok   ":"FAIL ",
            row.variant,static_cast<int>(seen),failed.ends,static_cast<int>(finished),closing.ends);
        bad+=ok?0:1;
    }
    return bad?1:0;
}

// An answered call whose reception fails. Exit 20: that call is over; 5: it is
// still up or unknown; 0: nothing was asked; 99: the call was ended.
static int reception_fault(std::string const& variant){
    using namespace denwamate::phone;
    WorkerLink link(GetStdHandle(STD_INPUT_HANDLE),GetStdHandle(STD_OUTPUT_HANDLE),nullptr);
    SyntheticCall call{variant};
    bool asked=false;
    HangUp result=HangUp::failed;
    link.settle_call=[&](bool failed){
        asked=failed;
        return result=failed?observe_failed_call(call):end_retained_call(call);
    };
    if(!link.handshake()||!link.idle_route(true))return 8;
    if(!link.accepted()){
        link.settle(true); // WSL stopped instead of attaching the reception.
    }else if(variant=="preready"){
        // Answered, moved to the phone before this PC ever had the audio: this
        // cannot be told apart from the answered call's first state.
        if(!link.failure_stop())return 8; // The media failed before output readiness.
        link.settle(true);
    }else{
        if(!link.output_ready())return 8;
        CallInput input([]{return true;},[&](double first,auto const& f){return link.capture(first,f);});
        ClosingAudio closing(std::vector<int16_t>(4800,2400),[&](char state,std::string const& token){
            return link.closing_result(state,token);});
        CallOutput output([&](auto& f){return link.pull(f,[&](char c,std::string const& t){return closing.command(c,t);});});
        int block=0;
        for(;block<15000;++block){
            std::array<int16_t,80> samples{};
            for(size_t j=0;j<samples.size();++j)samples[j]=static_cast<int16_t>(
                9000*std::sin(6.283185307179586*530*(block*80+j)/16000.));
            // gap: the phone audio stops reaching WSL while the call stays up.
            if((variant!="gap" || block<600) && !input.receive(samples.data(),samples.size()))break;
            if(!closing.completed())return 15;
            if(!output.fill(samples.data(),samples.size()))break;
            if(!closing.render(samples.data(),samples.size()))return 16;
            // user: the person moves the call to the phone, which ends the media.
            if(variant=="user" && block==600){
                link.output_effects.normal_duration=true;
                link.media_seen=2;link.media_audio=3;
                hf_incoming::media::Result r{};r.stage="stream";r.status="authorization-stopped";
                link.media_outcome(r,3000);
                break;
            }
            Sleep(5);
        }
        if(block==15000 || !link.await_stop(30000))return 11;
        link.settle(true);
    }
    if(call.ends)return 99;
    if(!asked)return 0;
    return result==HangUp::already_ended?20:5;
}

// Called only by the isolated local acceptance test; no Windows device APIs.
int main(int argc,char** argv) {
    using namespace denwamate::phone;
    if(argc!=2)return 1;
    if(std::string(argv[1])=="not-admitted" || std::string(argv[1])=="blocked-route" ||
       std::string(argv[1])=="not-admitted-cannot" || std::string(argv[1])=="stop-unconfirmed"){
        WorkerLink link(GetStdHandle(STD_INPUT_HANDLE),GetStdHandle(STD_OUTPUT_HANDLE),nullptr);
        bool blocked=std::string(argv[1])=="blocked-route";
        bool unconfirmed=std::string(argv[1])=="stop-unconfirmed";
        bool waiting_cannot=std::string(argv[1])=="not-admitted-cannot" || unconfirmed;
        if(!link.handshake() || !(waiting_cannot?link.idle_waiting():link.idle_route(!blocked)))return 12;
        if(waiting_cannot && !unconfirmed)Sleep(1000);
        if(!blocked && !unconfirmed && !link.no_admission())return 12;
        for(int i=0;i<1000;++i){if(!link.standby_current())return link.stop_received()?(unconfirmed?4:0):13;Sleep(5);}
        return 14;
    }
    if(std::string(argv[1])=="closing-desk")return closing_desk();
    if(std::string(argv[1]).rfind("reception-fault-",0)==0)
        return reception_fault(std::string(argv[1]).substr(16));
    if(std::string(argv[1])=="reception-remote-end"){
        // The caller hangs up first: report the ended media, then wait for WSL's S.
        WorkerLink link(GetStdHandle(STD_INPUT_HANDLE),GetStdHandle(STD_OUTPUT_HANDLE),nullptr);
        if(!link.handshake()||!link.idle_route(true)||!link.accepted()||!link.output_ready())return 8;
        CallInput input([]{return true;},[&](double first,auto const& f){return link.capture(first,f);});
        ClosingAudio closing(std::vector<int16_t>(4800,2400),[&](char state,std::string const& token){
            return link.closing_result(state,token);});
        CallOutput output([&](auto& f){return link.pull(f,[&](char c,std::string const& t){return closing.command(c,t);});});
        for(int block=0;block<400;++block){
            std::array<int16_t,80> samples{};
            for(size_t j=0;j<samples.size();++j)samples[j]=static_cast<int16_t>(
                9000*std::sin(6.283185307179586*530*(block*80+j)/16000.));
            if(!input.receive(samples.data(),samples.size()))return 9;
            if(!output.fill(samples.data(),samples.size()))return 10; // WSL must not stop first
            if(!closing.render(samples.data(),samples.size()))return 16;
            Sleep(5);
        }
        // Real workers release their audio pins (up to ~4 s) and re-observe the
        // call before reporting; capture is silent meanwhile.
        Sleep(5500);
        link.output_effects.normal_duration=true;
        link.media_seen=3;link.media_audio=3;
        hf_incoming::media::Result r{};r.stage="stream";r.status="authorization-stopped";
        link.media_outcome(r,6000);
        // The far side already hung up: ending a call here would be wrong.
        SyntheticCall call{"gone"};
        link.settle_call=[&](bool failed){return failed?observe_failed_call(call):end_retained_call(call);};
        if(!link.await_stop(30000))return 19;
        link.settle(true);
        return call.ends?99:20;
    }
    if(std::string(argv[1])=="paced-reply" || std::string(argv[1])=="paced-reply-slow"){
        // Paced like the phone pins: one 480-sample capture packet and one
        // render packet (16 kHz) every 30 ms, or every 35 ms as the real pins
        // complete them (85.7% of real time on every measured call), for 8 s;
        // then the caller hangs up and the media outcome reports the AI frames
        // played, dropped and skipped. Standard error gets the voiced AI audio
        // rendered, in 20 ms frames.
        const long long period_ms=std::string(argv[1])=="paced-reply-slow"?35:30;
        unsigned long long voiced=0;
        WorkerLink link(GetStdHandle(STD_INPUT_HANDLE),GetStdHandle(STD_OUTPUT_HANDLE),nullptr);
        if(!link.handshake()||!link.idle_route(true)||!link.accepted()||!link.output_ready())return 8;
        CallInput input([]{return true;},[&](double first,auto const& f){return link.capture(first,f);});
        ClosingAudio closing(std::vector<int16_t>(4800,2400),[&](char state,std::string const& token){
            return link.closing_result(state,token);});
        CallOutput output([&](auto& f){return link.pull(f,[&](char c,std::string const& t){return closing.command(c,t);});});
        HANDLE timer=CreateWaitableTimerExW(nullptr,nullptr,CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,TIMER_ALL_ACCESS);
        if(!timer)return 21;
        LARGE_INTEGER frequency{},start{},now{};
        QueryPerformanceFrequency(&frequency);QueryPerformanceCounter(&start);
        const int packets=static_cast<int>(8000/period_ms);
        for(int packet=0;packet<packets;++packet){
            std::array<int16_t,480> samples{};
            for(size_t j=0;j<samples.size();++j)samples[j]=static_cast<int16_t>(
                9000*std::sin(6.283185307179586*530*(packet*480+j)/16000.));
            if(!input.receive(samples.data(),samples.size())){CloseHandle(timer);return 9;}
            if(!output.fill(samples.data(),samples.size())){CloseHandle(timer);return 10;}
            for(auto s:samples)voiced+=s>1000?1:0;
            if(!closing.render(samples.data(),samples.size())){CloseHandle(timer);return 16;}
            const long long due=start.QuadPart+(packet+1LL)*frequency.QuadPart*period_ms/1000;
            QueryPerformanceCounter(&now);
            if(due>now.QuadPart){
                LARGE_INTEGER relative{};relative.QuadPart=-((due-now.QuadPart)*10000000/frequency.QuadPart);
                if(!SetWaitableTimer(timer,&relative,0,nullptr,nullptr,FALSE) ||
                   WaitForSingleObject(timer,INFINITE)!=WAIT_OBJECT_0){CloseHandle(timer);return 21;}
            }
        }
        CloseHandle(timer);
        link.output_effects.normal_duration=true;
        link.media_seen=3;link.media_audio=3;
        hf_incoming::media::Result r{};r.stage="stream";r.status="authorization-stopped";
        link.media_outcome(r,packets*period_ms);
        std::fprintf(stderr,"voiced_frames=%llu\n",voiced/320);std::fflush(stderr);
        SyntheticCall call{"gone"};
        link.settle_call=[&](bool failed){return failed?observe_failed_call(call):end_retained_call(call);};
        if(!link.await_stop(30000))return 19;
        link.settle(true);
        return call.ends?99:20;
    }
    bool missing_end=std::string(argv[1])=="reception-finish-unconfirmed";
    bool require_finish=missing_end || std::string(argv[1])=="reception-finish";
    if(require_finish || std::string(argv[1])=="exchange" || std::string(argv[1])=="reception" || std::string(argv[1])=="reception-ended"){
        bool ended=(!missing_end && require_finish) || std::string(argv[1])=="reception-ended";
        bool reception=require_finish || ended || std::string(argv[1])=="reception";
        WorkerLink link(GetStdHandle(STD_INPUT_HANDLE),GetStdHandle(STD_OUTPUT_HANDLE),nullptr);
        if(!link.handshake()||!link.idle_route(true)||!link.accepted()||!link.output_ready())return 8;
        bool heard=false;
        CallInput input([]{return true;},[&](double first,auto const& f){return link.capture(first,f);});
        // A synthetic pin: each next block acknowledges the previous write,
        // not the render callback or an actual phone speaker.
        ClosingAudio closing(std::vector<int16_t>(4800,2400),[&](char state,std::string const& token){
            return link.closing_result(state,token);});
        CallOutput output([&](auto& f){return link.pull(f,[&](char c,std::string const& t){return closing.command(c,t);});});
        double re=0,im=0;
        for(int block=0;block<(reception?15000:500);++block){
            std::array<int16_t,80> samples{};
            for(size_t j=0;j<samples.size();++j)samples[j]=static_cast<int16_t>(
                9000*std::sin(6.283185307179586*530*(block*80+j)/16000.));
            if(require_finish && block>200)samples.fill(0); // caller stops speaking
            if(!input.receive(samples.data(),samples.size()))return 9;
            if(!closing.completed())return 15;
            if(!output.fill(samples.data(),samples.size())){
                auto decision=link.take_after_stop();
                if(decision==WorkerLink::AfterStop::failed)return 18; // Not a failed reception.
                if((decision==WorkerLink::AfterStop::closing)!=require_finish)return 17;
                return heard && link.stop_received()?(ended?20:0):10;
            }
            if(!closing.render(samples.data(),samples.size()))return 16;
            for(size_t j=0;j<samples.size();++j){
                auto v=samples[j];
                if(!reception && v==1700)heard=true;
                double phase=6.283185307179586*660*((block%4)*80+j)/16000.;
                re+=v*std::cos(phase);im+=v*std::sin(phase);
            }
            if(block%4==3){
                if(reception && 2*std::hypot(re,im)/320>2000)heard=true;
                re=im=0;
            }
            Sleep(5);
        }
        return 11;
    }
    if(std::string(argv[1])=="capture"){
        if(_setmode(_fileno(stdout),_O_BINARY)==-1)return 2;
        int emitted=0;
        CallInput input([]{return true;},[&](auto const& f){
            return ++emitted==1 || std::fwrite(f.data(),sizeof(int16_t),f.size(),stdout)==f.size();
        });
        for(int i=0;i<8;++i){
            std::array<int16_t,80> samples{};
            for(size_t j=0;j<samples.size();++j)
                samples[j]=static_cast<int16_t>(9000*std::sin(6.283185307179586*530*(i*80+j)/16000.));
            if(!input.receive(samples.data(),samples.size()))return 3;
        }
        return emitted==2 && std::fflush(stdout)==0?0:4;
    }
    if(std::string(argv[1])!="playback" || _setmode(_fileno(stdin),_O_BINARY)==-1)return 5;
    bool eof=false,heard=false;
    CallOutput output([&](CallInput::Frame& f){
        auto n=std::fread(f.data(),sizeof(int16_t),f.size(),stdin);
        if(n==f.size())return Reply::available;
        eof=!n && std::feof(stdin);return Reply::stopped;
    });
    for(unsigned i=0;i<2000;++i){
        std::array<int16_t,320> samples{};
        if(!output.fill(samples.data(),samples.size()))return (heard && eof)?0:6;
        double re=0,im=0;
        for(size_t j=0;j<samples.size();++j){
            double phase=6.283185307179586*660*j/16000.;
            re+=samples[j]*std::cos(phase); im+=samples[j]*std::sin(phase);
        }
        if(2*std::hypot(re,im)/samples.size()>2000)heard=true;
    }
    return 7;
}
