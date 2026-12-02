// Desk check only: runs media.hpp's synthetic self-test (fake I/O backends).
// Passing it is not evidence that real HFP audio works.
#include "media.hpp"
#include "closing.hpp"
#include "call_input.hpp"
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
    struct Entry { Io* io; unsigned sequence; std::vector<int16_t> pcm; };
    std::deque<Entry> pending;
    unsigned submitted = 0, completed = 0, available = 0;
    Io const* terminal = nullptr;
    DWORD completion_bytes = sizeof(KSSTREAM_HEADER);
    std::vector<int16_t> completed_pcm;
    DWORD Reset(Io&) { return ERROR_SUCCESS; }
    bool Terminal(Io const& q) { return terminal == &q; }
    DWORD Submit(Io& q, DWORD code, void*, DWORD, void* out, DWORD size) {
        require(code == IOCTL_KS_WRITE_STREAM && size == sizeof(KSSTREAM_HEADER),
            "write header request shape");
        auto const& h = *static_cast<KSSTREAM_HEADER const*>(out);
        require(h.Data && h.DataUsed == h.FrameExtent && h.DataUsed % 2 == 0,
            "whole PCM16 samples in the submitted frame");
        auto first = static_cast<int16_t const*>(h.Data);
        pending.push_back({&q, ++submitted, {first, first + h.DataUsed / 2}});
        return ERROR_IO_PENDING;
    }
    DWORD ResultOf(Io& q) {
        if (!available || pending.empty() || pending.front().io != &q)
            return ERROR_IO_INCOMPLETE;
        completed = pending.front().sequence;
        completed_pcm.insert(completed_pcm.end(), pending.front().pcm.begin(), pending.front().pcm.end());
        terminal = &q;
        pending.pop_front();
        --available;
        q.bytes = completion_bytes;
        return ERROR_SUCCESS;
    }
};
void closing_queue(DWORD bytes, unsigned batch, bool interrupt, size_t clip_samples) {
    QueueIo io;
    std::vector<char> reports;
    unsigned expected_last = 0, reported_at = 0, renders = 0;
    const size_t final_render = (clip_samples * 2 + bytes / 2 - 1) / (bytes / 2);
    denwamate::phone::ClosingAudio closing(std::vector<int16_t>(clip_samples, 1000),
        [&](char state, std::string const&) {
            reports.push_back(state);
            if (state == 'D') reported_at = io.completed;
            return true;
        });
    Hooks hooks;
    hooks.authorized = [] { return true; };
    hooks.render = [&](int16_t* pcm, size_t n) {
        ++renders;
        if (renders == final_render) expected_last = io.submitted + 1;
        return closing.render(pcm, n);
    };
    hooks.write_finished = [&] { return closing.completed(); };
    Session call(L"synthetic", hooks);
    for (size_t i = 0; i < WriteDepth; ++i) call.Tx(i).Allocate({bytes, 3});
    require(call.WritePacket(io, true), "prime render queue");
    require(closing.command('F', std::string(32, 'a')), "start closing");
    for (unsigned tick = 0; tick < 64 * WriteDepth; ++tick) {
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
    require(call.r.write_completed_bytes == uint64_t(io.completed) * bytes,
        "completed-request PCM accounting excludes outstanding writes");
    call.stopping = true;
    require(!call.WritePacket(io) && io.submitted == count, "no write after stop");
    io.available = static_cast<unsigned>(io.pending.size());
    while (!io.pending.empty()) {
        Io* q = io.pending.front().io;
        require(Poll(*q, io), "drain fake write");
    }
    require(call.CanRelease(), "all fake writes terminal");
}
void render_sequence(DWORD bytes, unsigned batch, DWORD completion_bytes) {
    QueueIo io;
    io.completion_bytes = completion_bytes;
    int16_t next = 1;
    denwamate::phone::CallOutput source([&](auto& frame) {
        for (auto& sample : frame) sample = next++;
        return denwamate::phone::Reply::available;
    });
    unsigned callbacks = 0;
    Hooks hooks;
    hooks.authorized = [] { return true; };
    hooks.render = [&](int16_t* p, size_t n) { return source.fill(p, n); };
    hooks.write_finished = [&] { ++callbacks; return true; };
    Session call(L"synthetic", hooks);
    for (size_t i = 0; i < WriteDepth; ++i) call.Tx(i).Allocate({bytes, 3});
    require(call.WritePacket(io, true), "prime sequence test");
    for (unsigned i = 0; i < 6 * WriteDepth; ++i) {
        io.available = batch;
        require(call.WritePacket(io), "sequence refill");
    }
    const size_t silence = WriteDepth * bytes / 2;
    require(io.completed_pcm.size() > silence, "non-prime audio completed");
    require(std::all_of(io.completed_pcm.begin(), io.completed_pcm.begin() + silence,
        [](int16_t v) { return v == 0; }), "prime silence");
    for (size_t i = silence; i < io.completed_pcm.size(); ++i) {
        const size_t pos = i - silence;
        // Independent expected interpolation of an 8 kHz integer ramp.
        const int16_t expected = static_cast<int16_t>(pos / 2 + (pos & 1));
        require(io.completed_pcm[i] == expected, "PCM order across queue wrap and source frames");
    }
    require(callbacks == io.completed - WriteDepth, "one ACK per rendered write, none for prime");
    require(call.r.write_completed_bytes == uint64_t(io.completed) * bytes,
        "PCM accounting with both supported completion conventions");
    call.stopping = true;
    io.available = static_cast<unsigned>(io.pending.size());
    while (!io.pending.empty()) require(Poll(*io.pending.front().io, io), "terminal sequence cleanup");
    require(call.CanRelease(), "sequence ownership released");
}
void rejected_completion(DWORD bytes, DWORD returned) {
    QueueIo io;
    io.completion_bytes = returned;
    unsigned callbacks = 0;
    Hooks hooks;
    hooks.authorized = [] { return true; };
    hooks.render = [](int16_t*, size_t) { return true; };
    hooks.write_finished = [&] { ++callbacks; return true; };
    Session call(L"synthetic", hooks);
    call.tx.Allocate({bytes, 3});
    require(call.WritePacket(io), "submit incomplete-byte fixture");
    io.available = 1;
    require(!call.WritePacket(io) && callbacks == 0 && call.r.write_completed_bytes == 0,
        "unknown/partial completion cannot acknowledge the whole frame");
    require(io.submitted == 1 && call.CanRelease(), "failed completion has no refill");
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
        for (DWORD bytes : {DWORD{240}, DWORD{320}, DWORD{960}}) {
            for (unsigned batch : {1u, 3u, static_cast<unsigned>(WriteDepth)}) {
                for (size_t samples : {size_t{1}, size_t{180}, size_t{240}, size_t{480}, size_t{1300}}) {
                    closing_queue(bytes, batch, false, samples);
                    closing_queue(bytes, batch, true, samples);
                }
                render_sequence(bytes, batch, sizeof(KSSTREAM_HEADER));
                render_sequence(bytes, batch, bytes);
            }
            for (DWORD returned : {DWORD{0}, DWORD{2}, bytes - 2, bytes + 2})
                rejected_completion(bytes, returned);
        }
        std::puts("240/320/960 B render queues: PCM order, accounting, closing ACK, interruption, stop and partial completion checks passed");
        return 0;
    } catch (std::exception const& error) {
        std::printf("media self-test FAILED: %s\n", error.what());
        return 1;
    }
}
