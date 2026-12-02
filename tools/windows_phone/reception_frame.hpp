#pragma once
#include <array>
#include <cmath>
#include <cstdint>
#include <algorithm>

// One instance per admitted call. No sockets, storage, or shared call state.
class ReceptionFrame {
    static constexpr int N=63;
    std::array<double,N> taps{}, history{};
    std::array<int16_t,160> frame{};
    size_t pos=0, used=0;
    bool half=false;
public:
    ReceptionFrame() {
        constexpr double pi=3.14159265358979323846, fc=0.22;
        double sum=0;
        for(int i=0;i<N;++i){
            int t=i-N/2;
            taps[i]=(t?std::sin(2*pi*fc*t)/(pi*t):2*fc)*
                (0.42-0.5*std::cos(2*pi*i/(N-1))+0.08*std::cos(4*pi*i/(N-1)));
            sum+=taps[i];
        }
        for(auto& t:taps)t/=sum;
    }
    template<class Emit> bool feed(const int16_t* src,size_t n,Emit emit){
        for(size_t i=0;i<n;++i){
            history[pos]=src[i];pos=(pos+1)%N;half=!half;
            if(half)continue;
            double v=0;size_t j=pos;
            for(double t:taps){j=(j+N-1)%N;v+=history[j]*t;}
            frame[used++]=static_cast<int16_t>(std::clamp(std::lround(v),-32768L,32767L));
            if(used==frame.size()){used=0;if(!emit(frame))return false;}
        }
        return true;
    }
};
