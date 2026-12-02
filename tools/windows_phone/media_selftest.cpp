// Desk check only: runs media.hpp's synthetic self-test (fake I/O backends).
// Passing it is not evidence that real HFP audio works.
#include "media.hpp"
#include "closing.hpp"
#include <cstdio>
#include <deque>
#include <exception>

namespace {
using namespace hf_incoming::media;
using namespace hf_incoming::media::detail;
void require(bool ok, char const* message) {
    if (!ok) throw std::runtime_error(message);
}
struct QueueIo {
    struct Entry { Io* io; unsigned sequence; };
    std::deque<Entry> pending;
    unsigned submitted = 0, completed = 0, available = 0;
    DWORD Reset(Io&) { return ERROR_SUCCESS; }
    bool Terminal(Io const& q) { return q.bytes == sizeof(KSSTREAM_HEADER); }
    DWORD Submit(Io& q, DWORD, void*, DWORD, void*, DWORD) {
        pending.push_back({&q, ++submitted});
        return ERROR_IO_PENDING;
    }
    DWORD ResultOf(Io& q) {
        if (!available || pending.empty() || pending.front().io != &q)
            return ERROR_IO_INCOMPLETE;
        completed = pending.front().sequence;
        pending.pop_front();
        --available;
        q.bytes = sizeof(KSSTREAM_HEADER);
        return ERROR_SUCCESS;
    }
};
void closing_queue(unsigned batch, bool interrupt) {
    QueueIo io;
    std::vector<char> reports;
    unsigned expected_last = 0, reported_at = 0, renders = 0;
    // Three writes: the clip ends inside a batch, not at the queue boundary.
    denwamate::phone::ClosingAudio closing(std::vector<int16_t>(180, 1000),
        [&](char state, std::string const&) {
            reports.push_back(state);
            if (state == 'D') reported_at = io.completed;
            return true;
        });
    Hooks hooks;
    hooks.authorized = [] { return true; };
    hooks.render = [&](int16_t* pcm, size_t n) {
        ++renders;
        if (renders == 3) expected_last = io.submitted + 1;
        return closing.render(pcm, n);
    };
    hooks.write_finished = [&] { return closing.completed(); };
    Session call(L"synthetic", hooks);
    for (size_t i = 0; i < WriteDepth; ++i) call.Tx(i).Allocate({240, 3});
    require(call.WritePacket(io, true), "prime render queue");
    require(closing.command('F', std::string(32, 'a')), "start closing");
    for (unsigned tick = 0; tick < 3 * WriteDepth; ++tick) {
        io.available = batch;
        require(call.WritePacket(io), "closing must permit writes after its final queued packet");
        if (interrupt && renders >= 1 && reports.back() != 'I')
            require(closing.command('C', std::string(32, 'a')), "interrupt closing");
        if (reported_at) break;
    }
    if (interrupt)
        require(reports == std::vector<char>({'B', 'I'}), "cancelled closing cannot report played");
    else {
        require(expected_last && reported_at == expected_last,
            "closing ACK must follow its own final completion, not an older write");
        require(reports == std::vector<char>({'B', 'D'}), "closing ACK exactly once");
    }
    auto count = io.submitted;
    require(call.r.write_completed_bytes == uint64_t(io.completed) * 240,
        "completed PCM bytes exclude outstanding writes");
    call.stopping = true;
    require(!call.WritePacket(io) && io.submitted == count, "no write after stop");
    io.available = static_cast<unsigned>(io.pending.size());
    while (!io.pending.empty()) {
        Io* q = io.pending.front().io;
        require(Poll(*q, io), "drain fake write");
    }
    require(call.CanRelease(), "all fake writes terminal");
}
void output_wakes_loop() {
    Hooks hooks;
    hooks.render = [](int16_t*, size_t) { return true; };
    Session call(L"synthetic", hooks);
    call.rx.io.event = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    call.tx.io.event = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    require(call.rx.io.event && call.tx.io.event, "create synthetic wait events");
    std::array<HANDLE, 2> events{};
    call.rx.io.pending = call.tx.io.pending = true;
    DWORD count = call.StreamWaitHandles(events);
    require(count == 2, "duplex wait includes both directions");
    SetEvent(call.tx.io.event);
    require(WaitForMultipleObjects(count, events.data(), FALSE, 0) == WAIT_OBJECT_0 + 1,
        "render completion wakes loop while capture is pending");
    call.tx.io.pending = false;
    require(call.StreamWaitHandles(events) == 1 && events[0] == call.rx.io.event,
        "completed write is not waited on");
    call.rx.io.pending = false;
    require(call.StreamWaitHandles(events) == 0, "no pending wait");
    CloseHandle(call.rx.io.event);
    CloseHandle(call.tx.io.event);
}
}

int main() {
    try {
        unsigned passed = hf_incoming::media::SelfTest();
        std::printf("media self-test passed: %u checks\n", passed);
        output_wakes_loop();
        for (unsigned batch : {1u, 3u, static_cast<unsigned>(WriteDepth)}) {
            closing_queue(batch, false);
            closing_queue(batch, true);
        }
        std::puts("render queue: ordered closing ACK, interruption and stop passed");
        return 0;
    } catch (std::exception const& error) {
        std::printf("media self-test FAILED: %s\n", error.what());
        return 1;
    }
}
