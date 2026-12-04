#pragma once
#include <algorithm>
#include <cstdint>
#include <functional>
#include <string>
#include <vector>

namespace denwamate::phone {
// The packaged closing is 8 kHz PCM16 mono; phone output is 16 kHz.
// Acknowledgment means local driver completion, not remote audibility.
class ClosingAudio {
    std::vector<int16_t> clip_;
    std::string token_;
    std::function<bool(char,std::string const&)> report_;
    size_t offset_=0;
    uint64_t rendered_=0, completed_=0, last_write_=0;
    bool active_=false,last_packet_=false,played_=false;
public:
    ClosingAudio(std::vector<int16_t> clip,std::function<bool(char,std::string const&)> report):
        clip_(std::move(clip)),report_(std::move(report)){}
    bool command(char cmd,std::string const& token){
        if(token.size()!=32 || token.find_first_not_of("0123456789abcdef")!=std::string::npos)return false;
        if(cmd=='C'){
            if(token!=token_ || (!active_ && !played_))return false;
            active_=last_packet_=played_=false;last_write_=0;token_.clear();return report_('I',token);
        }
        if(cmd!='F' || active_ || token==token_)return false;
        if(clip_.empty())return report_('E',token);
        token_=token;offset_=0;active_=true;last_packet_=played_=false;last_write_=0;
        return report_('B',token_);
    }
    bool render(int16_t* out,size_t count){
        ++rendered_;
        if(!active_)return true;
        // Keep the queue alive while the final closing write is pending.
        if(last_packet_){std::fill_n(out,count,int16_t{});return true;}
        for(size_t i=0;i<count;++i){
            if(offset_>=clip_.size()*2){out[i]=0;continue;}
            size_t n=offset_/2;auto cur=clip_[n];auto prev=n?clip_[n-1]:int16_t{};
            out[i]=offset_%2?cur:static_cast<int16_t>((int(prev)+cur)/2);
            ++offset_;
        }
        last_packet_=offset_==clip_.size()*2;
        if(last_packet_)last_write_=rendered_;
        return true;
    }
    bool completed(){
        if(completed_>=rendered_)return true;
        ++completed_;
        if(!active_ || !last_packet_ || completed_!=last_write_)return true;
        active_=last_packet_=false;played_=true;
        return report_('D',token_);
    }
};

// The one retained call of this reception, after S. Only the played closing of
// a normally finished reception may end it. A failed reception never does. The
// values are the byte reported to WSL after a failed reception.
enum class HangUp : unsigned char { ended=1, already_ended=2, taken_over=3, other_call=4, failed=5, left_connected=6 };
enum class CallState { talking, held, ended, other };

// Finishing after the played closing: true only while the retained call is
// still ours, still talking and its audio still on this PC.
template<class Call> bool may_end_call(Call& call,HangUp& why){
    why=HangUp::failed;
    if(!call.owned())return false;
    auto state=call.state();
    if(state==CallState::talking && !call.audio_local()){
        // A far-side hang-up can move the audio before the status reaches Ended.
        if(!call.ended_shortly()){why=HangUp::taken_over;return false;}
        state=CallState::ended;
    }
    if(state==CallState::ended)why=HangUp::already_ended;
    if(state==CallState::held)why=HangUp::taken_over;
    return state==CallState::talking;
}

// Never ends another call, never retries, and treats every unknown as failure.
template<class Call> HangUp end_retained_call(Call& call) noexcept{
    try {
        HangUp why=HangUp::failed;
        if(!may_end_call(call,why))return why;
        unsigned same=0,others=0;
        if(!call.active_calls(same,others))return HangUp::failed;
        if(others)return HangUp::other_call;
        if(same!=1)return call.state()==CallState::ended?HangUp::already_ended:HangUp::failed;
        if(!may_end_call(call,why))return why;
        if(!call.end())return call.state()==CallState::ended?HangUp::already_ended:HangUp::failed;
        return call.wait_ended()?HangUp::ended:HangUp::failed;
    }catch(...){return HangUp::failed;}
}

// A failed reception never ends the call. Windows ends a call unconditionally:
// no request means "only while its audio is still on this PC", so the person can
// move it to the phone after any last check, and the observed audio device can
// lag behind the phone. Only report: over, still connected, or unknown.
template<class Call> HangUp observe_failed_call(Call& call) noexcept{
    try {
        if(!call.owned())return HangUp::failed;
        // A far-side hang-up can stop the audio before the status reaches Ended.
        if(call.state()==CallState::ended || call.ended_shortly())return HangUp::already_ended;
        auto state=call.state();
        return state==CallState::talking || state==CallState::held?HangUp::left_connected:HangUp::failed;
    }catch(...){return HangUp::failed;}
}
}
