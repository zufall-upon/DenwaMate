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
}
