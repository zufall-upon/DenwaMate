#pragma once
#include "media.hpp"
#include "reception_frame.hpp"

namespace denwamate::phone {
// Owned by a single admitted call. The caller checks BOTH the current phone
// call and the original DenwaMate binding; enqueue must be bounded/nonblocking.
// This input is not evidence that an output stream exists (no duplex-ready).
class CallInput {
public:
    using Frame = std::array<int16_t,160>;
    using Current = std::function<bool()>;
    using Deliver = std::function<bool(Frame const&)>;
    using TimedDeliver = std::function<bool(double,Frame const&)>;
    CallInput(Current current, Deliver deliver) :
        current_(std::move(current)), deliver_(std::move(deliver)) {}
    CallInput(Current current, TimedDeliver deliver) :
        current_(std::move(current)),timed_(std::move(deliver)) {}
    CallInput(CallInput const&) = delete;
    CallInput& operator=(CallInput const&) = delete;
    bool current() {
        if (!closed_) {
            try { if (current_ && (deliver_ || timed_) && current_()) return true; } catch (...) {}
            closed_ = true;
        }
        return false;
    }
    bool receive(int16_t const* data, size_t samples) {
        if (!current()) return false;
        if (samples && !data) { closed_ = true; return false; }
        try {
            const double observed=GetTickCount64()/1000.;
            for(size_t pos=0;pos<samples;){
                // First possible sample time in this completed driver packet;
                // do not re-date an accumulated partial frame on its last read.
                if(!partial_)first_=observed-static_cast<double>(samples-pos-1)/16000.;
                size_t take=(std::min)(samples-pos,320-partial_);
                if(!converter_.feed(data+pos,take,[this](Frame const& frame) {
                    if(current() && (timed_?timed_(first_,frame):deliver_(frame)))return true;
                    closed_=true;return false;
                }))return false;
                pos+=take;partial_=(partial_+take)%320;
            }
            return true;
        } catch (...) { closed_ = true; return false; }
    }
private:
    Current current_;
    Deliver deliver_;
    TimedDeliver timed_;
    size_t partial_=0;
    double first_=0;
    ReceptionFrame converter_;
    bool closed_=false;
};

// One owned Windows worker per call: media::Run refuses reuse of that process.
inline hf_incoming::media::Result receive_call(std::wstring const& exact_target,
    CallInput::Current current, CallInput::Deliver deliver) {
    CallInput input(std::move(current), std::move(deliver));
    return hf_incoming::media::Run(exact_target, {
        [&]{return input.current();},
        [&](int16_t const* pcm,size_t n){return input.receive(pcm,n);}
    });
}

// Nonblocking source: empty=underrun (silence), stopped=terminal. The source
// discards stale or mismatched-generation frames before returning "available".
enum class Reply { empty, available, stopped };
class CallOutput {
public:
    using Pull = std::function<Reply(CallInput::Frame&)>;
    explicit CallOutput(Pull pull) : pull_(std::move(pull)) {}
    bool fill(int16_t* out,size_t n) {
        if (closed_ || !pull_ || (!out && n)) return false;
        for(size_t i=0;i<n;++i) {
            if (pos_==320) {
                auto status=pull_(frame_);
                if(status==Reply::stopped){closed_=true;return false;}
                if(status==Reply::empty){
                    std::fill_n(out+i,n-i,int16_t{}); prev_=0;return true;
                }
                pos_=0;
            }
            auto sample=frame_[pos_/2];
            if(pos_&1){out[i]=sample;prev_=sample;}
            else out[i]=static_cast<int16_t>((int(prev_)+sample)/2);
            ++pos_;
        }
        return true;
    }
private:
    Pull pull_;
    CallInput::Frame frame_{};
    size_t pos_=320;
    int16_t prev_=0;
    bool closed_=false;
};
struct OutputEffects {
    std::function<bool(int16_t*,size_t)> render{};
    std::function<bool()> completed{};
    uint32_t stream_ms=30000;
    bool normal_duration=false;
};
template<class Deliver> inline hf_incoming::media::Result duplex_call(std::wstring const& exact_target,
    CallInput::Current current, Deliver deliver, CallOutput::Pull pull,
    std::function<bool()> ready, OutputEffects effects={}) {
    if (!pull || !ready) return hf_incoming::media::Run({}, {});
    CallInput input(std::move(current), std::move(deliver));
    CallOutput output(std::move(pull));
    return hf_incoming::media::Run(exact_target, {
        [&]{return input.current();},
        [&](int16_t const* pcm,size_t n){return input.receive(pcm,n);},
        [&](int16_t* pcm,size_t n){return input.current() && output.fill(pcm,n) &&
            (!effects.render || effects.render(pcm,n));},
        [&]{return input.current() && ready();},effects.completed,effects.stream_ms,effects.normal_duration
    });
}
}
