#pragma once
#include "unanswered.hpp"
#include <cstdint>

namespace denwamate::phone {
enum class Route { can, cannot, unknown, unsafe };
enum class Scan { idle, direction_pending, incoming, unsafe, busy };
enum class Progress { waiting, accepted, skipped, withdrawn, unsafe };
enum class NormalOutcome { admitted, not_admitted, idle_stopped, unsafe };

// A bounded wait lost authorization and its operation is already terminal.
// This alone says nothing about who stopped it or which resources were used.
struct WaitRevoked {};

// Bound repeated initial Unknown observations, not the later standby period.
// This matches the existing native asynchronous-operation limit.
inline constexpr uint64_t InitialRouteWaitMs=45000;

// The real retained call and the synthetic event driver use this same
// admission logic. An unsuccessful or uncertain invocation is never retried.
class Admission {
public:
    Admission(uint64_t at,uint64_t wait):timer_(at,wait){}
    template<class Environment> bool accept_due(Environment& e) {
        if(closed_ || claimed_)return false;
        try {
            if(!e.current()){closed_=true;return false;}
            auto seen=e.snapshot();
            note(seen);
            if(seen==Seen::talking || seen==Seen::ended)withdrawn_=true;
            if(!timer_.observe(e.now(),seen,e.current()))return false;
            auto fresh=e.snapshot();
            note(fresh);
            if(fresh==Seen::talking || fresh==Seen::ended)withdrawn_=true;
            if(!timer_.claim(e.now(),fresh,e.current()))return false;
            // The exact-call refresh may wait on an asynchronous operation.
            // Check routing after it, not with a Can captured before the wait.
            // Owner decision: routing status is recorded but never blocks the
            // answer; a wrong/unavailable audio device is reported after accept.
            auto route=e.route();
            route_=static_cast<unsigned char>(static_cast<int>(route)+1);
            if(!e.current()){closed_=true;return false;}
            auto last=e.retained_state();
            note(last);
            if(!e.current()){closed_=true;return false;}
            if(last!=Seen::ringing){
                withdrawn_=last==Seen::talking || last==Seen::ended;
                closed_=true;
                return false;
            }
            claimed_=true; // Includes an invocation that throws or returns failure.
            accepted_=e.accept();
            if(!accepted_)closed_=true;
            return accepted_;
        } catch(...){closed_=true;throw;}
    }
    void cancel(){closed_=true;timer_.cancel();}
    bool retired_without_accept()const{return !accepted_ && (closed_ || timer_.retired());}
    bool withdrawn_before_accept()const{return withdrawn_ && !claimed_;}
    bool skipped_before_accept()const{return skipped_ && !claimed_;}
    bool accepted()const{return accepted_;}
    // Numeric observations only (enum value + 1; 0 = not observed).
    unsigned char route_code()const{return route_;}
    unsigned char seen_code()const{return seen_;}
private:
    void note(Seen s){seen_=static_cast<unsigned char>(static_cast<int>(s)+1);}
    unsigned char route_=0,seen_=0;
    Unanswered timer_;
    bool closed_=false,claimed_=false,accepted_=false,withdrawn_=false,skipped_=false;
};

// The adapter owns the exact target, line, retained call, clock and pipe.
// No observation after current() fails is authorized by this loop.
template<class Environment>
NormalOutcome run_normal_standby(Environment& e,uint64_t wait_ms) {
    if(!wait_ms || !e.current())return NormalOutcome::unsafe;
    bool seen_idle=false;
    // Last announced idle route (W/B). Rechecked while idle so the owner can
    // see live whether an answer is currently possible (e.g. another headset).
    Route announced=Route::unknown;
    uint64_t route_checked=0;
    bool resolving_route=false;
    uint64_t route_started=0;
    auto route_expired=[&]{
        if(!resolving_route)return false;
        auto now=e.now();
        return now<route_started || now-route_started>=InitialRouteWaitMs;
    };
    while(e.current()){
        if(!seen_idle && route_expired())return NormalOutcome::unsafe;
        Scan scan;
        try {scan=e.scan();}
        catch(WaitRevoked const&){
            // W/B was sent. This loop is never re-entered after end_pending(),
            // and no media was opened. EOF cannot substitute for the owner's S.
            if(seen_idle && e.stop_received())return NormalOutcome::idle_stopped;
            throw;
        }
        if(!e.current() || (!seen_idle && route_expired()) || scan==Scan::unsafe)return NormalOutcome::unsafe;
        if(scan==Scan::busy){
            // The user's own active call: nothing is retained or answered.
            e.sleep(100);
            continue;
        }
        if(scan==Scan::idle){
            if(!seen_idle){
                auto route=e.route();
                if(!e.current() || route_expired())return NormalOutcome::unsafe;
                if(route==Route::unknown){
                    if(!resolving_route){route_started=e.now();resolving_route=true;}
                    e.sleep(100);
                    continue;
                }
                if((route!=Route::can && route!=Route::cannot) || !e.announce(route))
                    return NormalOutcome::unsafe;
                announced=route;route_checked=e.now();
            } else if(e.now()-route_checked>=1000){
                route_checked=e.now();
                auto route=e.route();
                if(!e.current())return NormalOutcome::unsafe;
                // Unknown keeps the last state; admission rechecks routing anyway.
                if((route==Route::can || route==Route::cannot) && route!=announced){
                    if(!e.announce(route))return NormalOutcome::unsafe;
                    announced=route;
                }
            }
            seen_idle=true;
            e.sleep(100);
            continue;
        }
        if(!seen_idle)return NormalOutcome::unsafe;
        // Once a call is observed, failed retention, cancellation and unknown
        // outcomes cannot turn an empty enumeration into confirmed call end.
        e.end_pending();
        if(scan==Scan::direction_pending){
            scan=e.resolve_direction();
            if(!e.current() || scan==Scan::unsafe)return NormalOutcome::unsafe;
            if(scan==Scan::idle){
                e.end_observed();
                continue;
            }
            if(scan!=Scan::incoming)return NormalOutcome::unsafe;
        }
        if(!e.retain(wait_ms))return NormalOutcome::unsafe;
        while(e.current()){
            auto progress=e.advance();
            if(progress==Progress::accepted)return NormalOutcome::admitted;
            if(progress==Progress::unsafe)return NormalOutcome::unsafe;
            if(progress==Progress::skipped || progress==Progress::withdrawn){
                while(e.current()){
                    auto seen=e.retained_snapshot();
                    if(seen==Seen::ended){
                        if(!e.current() || !e.same_ended())return NormalOutcome::unsafe;
                        if(!e.current())return NormalOutcome::unsafe;
                        e.end_observed();
                        if(!e.no_admission())return NormalOutcome::unsafe;
                        auto until=e.now()+2000;
                        while(e.now()<until && e.current())e.sleep(5);
                        return e.stop_received()?NormalOutcome::not_admitted:NormalOutcome::unsafe;
                    }
                    if(seen!=Seen::talking && !(progress==Progress::skipped && seen==Seen::ringing))
                        return NormalOutcome::unsafe;
                    e.sleep(100);
                }
                return NormalOutcome::unsafe;
            }
            e.sleep(50);
        }
        return NormalOutcome::unsafe;
    }
    return NormalOutcome::unsafe;
}
}
