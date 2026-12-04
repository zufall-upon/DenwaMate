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

// Ending the one retained call of this reception, after the closing was played
// or because the reception failed. The values are the byte reported to WSL.
enum class HangUp : unsigned char { ended=1, already_ended=2, taken_over=3, other_call=4, failed=5 };
enum class CallState { talking, held, ended, other };

// True only while the retained call is still ours to end. audio_was_local: the
// reception had the call audio on this PC (or Windows accepted moving it here),
// so audio found elsewhere means a person took the call over on the phone.
// Before that, a phone-side move cannot be told apart from the answered call's
// first state; the failed reception ends it rather than leave the caller in
// silence.
template<class Call> bool may_end_call(Call& call,bool audio_was_local,HangUp& why){
    why=HangUp::failed;
    if(!call.owned())return false;
    auto state=call.state();
    if(state==CallState::talking && audio_was_local && !call.audio_local()){
        // A far-side hang-up can move the audio before the status reaches Ended.
        if(!call.ended_shortly()){why=HangUp::taken_over;return false;}
        state=CallState::ended;
    }
    if(state==CallState::ended)why=HangUp::already_ended;
    if(state==CallState::held)why=HangUp::taken_over;
    return state==CallState::talking;
}

// Never ends another call, never retries, and treats every unknown as failure.
template<class Call> HangUp end_retained_call(Call& call,bool audio_was_local) noexcept{
    try {
        HangUp why=HangUp::failed;
        if(!may_end_call(call,audio_was_local,why))return why;
        unsigned same=0,others=0;
        if(!call.active_calls(same,others))return HangUp::failed;
        if(others)return HangUp::other_call;
        if(same!=1)return call.state()==CallState::ended?HangUp::already_ended:HangUp::failed;
        if(!may_end_call(call,audio_was_local,why))return why;
        if(!call.end())return call.state()==CallState::ended?HangUp::already_ended:HangUp::failed;
        return call.wait_ended()?HangUp::ended:HangUp::failed;
    }catch(...){return HangUp::failed;}
}
}
