#pragma once
#include <cstdint>

namespace denwamate::phone {
// Called serially by the worker that owns one retained PhoneCall. A snapshot is
// 'ringing' only after an exact-line query finds exactly this incoming call.
// Clock values are monotonic milliseconds; waiting never extends the deadline.
enum class Seen { ringing, talking, ended, changed, unknown };
class Unanswered {
public:
    Unanswered(uint64_t at,uint64_t wait):start_(at),last_(at),wait_(wait),closed_(!wait){}
    // Observe never grants acceptance. The caller must perform a separate,
    // current exact-call query before claim(), and must not retry an invocation.
    bool observe(uint64_t now,Seen seen,bool enabled) {
        ready_=check(now,seen,enabled) && now-start_>=wait_;
        return ready_;
    }
    bool claim(uint64_t now,Seen fresh,bool enabled) {
        if (!check(now,fresh,enabled) || !ready_ || now-start_<wait_) return false;
        closed_=true;
        return true;
    }
    void cancel(){closed_=true;}
    bool retired() const{return closed_;}
private:
    bool check(uint64_t now,Seen seen,bool enabled) {
        if (!enabled || now<last_ || seen!=Seen::ringing) closed_=true;
        last_=now;return !closed_;
    }
    uint64_t start_,last_,wait_;
    bool closed_,ready_=false;
};
}
