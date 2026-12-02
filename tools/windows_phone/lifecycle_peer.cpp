#include "call_input.hpp"
#include "worker_link.hpp"
#include "closing.hpp"
#include <cstdio>
#include <fcntl.h>
#include <io.h>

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
        return link.await_stop(30000)?20:19;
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
                bool requested=link.consume_finish();
                if(requested!=require_finish)return 17;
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
