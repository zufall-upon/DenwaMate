#pragma once

#include <windows.h>
#include <winioctl.h>
#include <devquery.h>
#include <setupapi.h>
#include <cfgmgr32.h>
#include <mmreg.h>
#include <ks.h>
#include <ksmedia.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <functional>
#include <limits>
#include <memory>
#include <new>
#include <optional>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <vector>

namespace hf_incoming::media {

struct Hooks {
    std::function<bool()> authorized;
    std::function<bool(const int16_t*, size_t)> receive;
    // Absent for capture-only sessions. Fill only from this call's gated reply queue.
    std::function<bool(int16_t*, size_t)> render{};
    std::function<bool()> output_ready{};
    std::function<bool()> write_finished{};
    uint32_t stream_ms=30000;
    bool normal_duration=false;
};

struct Result {
    char const* stage = "arguments";
    char const* status = "not-started";
    char const* cleanup_status = "not-needed";
    DWORD numeric_error = 0, cleanup_error = 0, cancel_error = 0;
    bool target_bound = false, receive_pin_created = false;
    bool stopped = false, cleanup_confirmed = false, process_exit_required = false;
    // Ordered, validated callback prefix only; not a hardware timestamp or
    // proof that an unreported driver-side sample loss was impossible.
    bool receive_continuous = false;
    unsigned get_calls = 0, state_sets = 0, state_completed = 0;
    unsigned read_submitted = 0, read_completed = 0;
    unsigned write_submitted = 0, write_completed = 0;
    uint64_t write_bytes = 0;
    unsigned cancel_calls = 0, cancel_not_found = 0, framing_reason = 0;
    unsigned pin3_state_mask = 0, pin3_reverse_mask = 0;
    DWORD pin3_create_error = 0, pin3_frame_bytes = 0;
    uint64_t received_samples = 0;
    // Stream loop profile (microseconds), for throughput diagnosis only.
    uint64_t loops = 0, wait_us = 0, auth_us = 0, receive_hook_us = 0, render_hook_us = 0;
    // Local I/O accounting only, not remote audibility or hardware timestamps.
    uint64_t write_completed_bytes = 0, stream_ms = 0;
    uint64_t write_empty_refills = 0, write_poll_gap_max_us = 0;
    // Capture completion spacing as handled by this loop (QPC). A late read
    // means the next completed block arrived at least ReadLateUs after the last.
    uint64_t read_gap_max_us = 0, read_late = 0;
};

namespace detail {

// No device work at static initialization. Run is one attempt per native process.
// After process_exit_required, the parent must exit this native process, confirm
// its termination, and only then perform registration cleanup in its supervisor.
inline std::atomic<bool> Attempted { false };
inline constexpr DWORD PropertyLimit = 65536, FrameLimit = 16384;
inline constexpr DWORD PreferredFrame = 640, MaxAlignmentMask = 4095;
// Capture reads kept queued on the pin. With one read, data arriving between a
// completion and the next submit was lost (observed ~20% of real time on HFP).
inline constexpr size_t ReadDepth = 8;
// Render writes kept queued for the same reason; one write advanced only once
// per driver period, so WSL output backed up and stalled the relay pipe.
// Four 30 ms writes keep about 120 ms queued (eight 10 ms writes kept 80 ms).
inline constexpr size_t WriteDepth = 4;
// Keep capture sizing unchanged. A KS PCM request is not a proven SCO/mSBC
// packet boundary. Real-call aggregates fit "request PCM duration + ~2.5 ms"
// per completion for render 240 B (10.04 ms), render 320 B (12.54 ms) and
// capture 960 B (32.7 ms). That is a hypothesis from three runs, not a driver
// contract. Candidate: render 960 B = 30 ms, predicted ~92% of real time.
inline constexpr DWORD CaptureBytes = 960, RenderBytes = 960;
inline constexpr ULONGLONG MediaMs = 30000, ControlMs = 2000, CleanupMs = 4000;
inline constexpr ULONGLONG ReadStallMs = 2000; // Trial continuity limit, not a service timing assumption.
inline constexpr uint64_t ReadLateUs = 60000; // Two 30 ms capture periods: diagnostic count only.
inline constexpr uint64_t MaxPcmBytes = 16000ULL * 2 * 30;
inline constexpr GUID NullGuid {};

// SDK constants, local to this header: no INITGUID side effects or uuid.lib.
inline constexpr GUID AudioCategory { STATIC_KSCATEGORY_AUDIO };
inline constexpr GUID PinSet { STATIC_KSPROPSETID_Pin };
inline constexpr GUID ConnectionSet { STATIC_KSPROPSETID_Connection };
inline constexpr GUID StandardInterface { STATIC_KSINTERFACESETID_Standard };
inline constexpr GUID StandardMedium { STATIC_KSMEDIUMSETID_Standard };
inline constexpr GUID AudioFormat { STATIC_KSDATAFORMAT_TYPE_AUDIO };
inline constexpr GUID PcmFormat { STATIC_KSDATAFORMAT_SUBTYPE_PCM };
inline constexpr GUID WaveSpecifier { STATIC_KSDATAFORMAT_SPECIFIER_WAVEFORMATEX };
inline constexpr GUID SystemMemory { STATIC_KSMEMORY_TYPE_SYSTEM };
inline constexpr GUID UserMemory { STATIC_KSMEMORY_TYPE_USER };
// Values from SDK devpkey.h; identities and property values never leave memory.
inline constexpr DEVPROPKEY Service {
    {0xa45c254e,0xdf1c,0x4efd,{0x80,0x20,0x67,0xd1,0x46,0xa8,0x50,0xe0}},6};
inline constexpr DEVPROPKEY Instance {
    {0x78c34fc8,0x104a,0x4aca,{0x9e,0xa4,0x52,0x4d,0x52,0x99,0x6e,0x57}},256};
inline constexpr DEVPROPKEY Parent {
    {0x4340a6c5,0x93fa,0x4706,{0x97,0x2c,0x7b,0x64,0x80,0x08,0xa5,0xa7}},8};
inline constexpr DEVPROPKEY ContainerKey {
    {0x8c7ed206,0x3f8a,0x4827,{0xb3,0xab,0xae,0x9e,0x1f,0xae,0xfc,0x6c}},2};
inline constexpr DEVPROPKEY Present {
    {0x540b947e,0x8b40,0x45bc,{0xa8,0xa2,0x6a,0x0b,0x89,0x4c,0xbd,0xa2}},5};
inline constexpr DEVPROPKEY Inf {
    {0xa8b865dd,0x2e3d,0x4094,{0xad,0x97,0xe5,0x93,0xa7,0x0c,0x75,0xd6}},5};
inline constexpr DEVPROPKEY Enabled {
    {0x026e516e,0xb814,0x414b,{0x83,0xcd,0x85,0x6d,0x6f,0xef,0x48,0x22}},3};

using UserCreatePin = DWORD (WINAPI*)(HANDLE, PKSPIN_CONNECT, ACCESS_MASK, PHANDLE);
static_assert(std::is_same_v<decltype(&KsCreatePin), UserCreatePin>);
static_assert(sizeof(wchar_t) == 2 && sizeof(KSDATARANGE) == 64);
inline bool ValidHandle(HANDLE h) { return h && h != INVALID_HANDLE_VALUE; }
inline DWORD LastError() { DWORD e = GetLastError(); return e ? e : ERROR_GEN_FAILURE; }
inline bool Equal(GUID const& a, GUID const& b) { return !!IsEqualGUID(a, b); }
inline bool EqualI(std::wstring const& a, std::wstring const& b)
{
    return CompareStringOrdinal(a.c_str(), -1, b.c_str(), -1, TRUE) == CSTR_EQUAL;
}
inline bool ValidTarget(std::wstring const& s)
{
    return !s.empty() && s.size() <= 4096 && s.find(L'\0') == s.npos;
}
template<class T>
inline bool CopyAt(BYTE const* p, size_t size, size_t offset, T& out)
{
    if (!p || offset > size || sizeof(T) > size - offset) return false;
    memcpy(&out, p + offset, sizeof(T));
    return true;
}
inline bool SameContainer(GUID const& a, GUID const& b)
{
    return !Equal(a, NullGuid) && !Equal(b, NullGuid) && Equal(a, b);
}
inline bool ReadGuid(DEVPROPTYPE type, ULONG size, void const* data, GUID& out)
{
    if (type != DEVPROP_TYPE_GUID || size != sizeof(GUID) || !data) return false;
    GUID v {};
    memcpy(&v, data, sizeof(v));
    if (Equal(v, NullGuid)) return false;
    out = v;
    return true;
}
inline bool ReadString(DEVPROPTYPE type, ULONG size, void const* data, std::wstring& out)
{
    if (type != DEVPROP_TYPE_STRING || !data || size < 4 || size > 8192 || size % 2)
        return false;
    std::wstring s(size / 2, L'\0');
    memcpy(s.data(), data, size);
    if (s.back() != L'\0') return false;
    s.pop_back();
    if (s.empty() || s.find(L'\0') != s.npos) return false;
    out = std::move(s);
    return true;
}
inline bool TargetRole(std::wstring const& service, std::wstring const& inf)
{
    return EqualI(service, L"BthHFEnum") && EqualI(inf, L"microsoft_bluetooth_hfp_hf.inf");
}
inline bool ChildRole(std::wstring const& service, std::wstring const& inf)
{
    return EqualI(service, L"BthHFAud") && EqualI(inf, L"microsoft_bluetooth_hfp.inf");
}
inline bool OtherAudio(std::wstring const& service, std::wstring const& inf)
{
    return EqualI(service, L"BthA2dp") && (EqualI(inf, L"microsoft_bluetooth_a2dp.inf") ||
        EqualI(inf, L"microsoft_bluetooth_a2dp_src.inf") ||
        EqualI(inf, L"microsoft_bluetooth_a2dp_snk.inf"));
}
struct Identity { std::wstring instance; GUID container {}; };
struct Candidate { std::wstring path, instance; DEVINST node = 0; };
inline bool SameIdentity(Identity const& a, Identity const& b)
{
    return !a.instance.empty() && a.instance == b.instance && SameContainer(a.container, b.container);
}
template<class Reader>
inline bool ReachesTarget(std::wstring child, std::wstring const& target, Reader read)
{
    if (child.empty() || target.empty() || child == target) return false;
    std::vector<std::wstring> seen { child };
    for (unsigned depth = 0; depth < 8; ++depth) {
        std::wstring parent;
        if (!read(child, parent) || parent.empty()) return false;
        for (auto const& v : seen) if (EqualI(v, parent)) return false;
        if (parent == target) return true;
        seen.push_back(parent);
        child = std::move(parent);
    }
    return false;
}
template<class Resolver>
inline bool SameFilterNode(std::wstring const& a, std::wstring const& b, DEVINST node, Resolver resolve)
{
    if (!ValidTarget(a) || !ValidTarget(b)) return false;
    DEVINST first = 0, second = 0;
    return resolve(a, first) && resolve(b, second) && first == second && first == node;
}
inline bool AddUnique(std::vector<Candidate>& list, Candidate const& c)
{
    if (c.path.empty() || c.instance.empty()) return false;
    for (auto const& v : list)
        if (EqualI(v.path, c.path)) return v.instance == c.instance && v.node == c.node;
    list.push_back(c);
    return list.size() <= 1;
}

struct Io {
    HANDLE owner = INVALID_HANDLE_VALUE, event = nullptr;
    OVERLAPPED ov {};
    DWORD bytes = 0, error = 0;
    bool pending = false, invoked = false, accepted = false, cancelled = false;
    // No resource-owning destructor: the enclosing heap Session is retained if
    // any request remains pending. No header/data/event can go out of scope.
    Io() = default;
    Io(Io const&) = delete;
    Io& operator=(Io const&) = delete;
};
struct NativeIo {
    DWORD Reset(Io& q) { return ResetEvent(q.event) ? ERROR_SUCCESS : LastError(); }
    DWORD Submit(Io& q, DWORD code, void* in, DWORD inSize, void* out, DWORD outSize)
    {
        return DeviceIoControl(q.owner, code, in, inSize, out, outSize, &q.bytes, &q.ov) ?
            ERROR_SUCCESS : LastError();
    }
    DWORD ResultOf(Io& q)
    {
        return GetOverlappedResult(q.owner, &q.ov, &q.bytes, FALSE) ? ERROR_SUCCESS : LastError();
    }
    bool Terminal(Io const& q) { return !!HasOverlappedIoCompleted(&q.ov); }
    DWORD Cancel(Io& q) { return CancelIoEx(q.owner, &q.ov) ? ERROR_SUCCESS : LastError(); }
};
template<class Backend>
inline bool Poll(Io& q, Backend& b)
{
    if (!q.pending) return true;
    DWORD e = b.ResultOf(q);
    if (e == ERROR_IO_INCOMPLETE) return false;
    // Invalid-handle/API-level failures are not proof of kernel completion.
    if (e == ERROR_INVALID_HANDLE || !b.Terminal(q)) { q.error = e ? e : ERROR_INVALID_DATA; return false; }
    q.pending = false;
    q.error = e;
    return true;
}
template<class Backend>
inline bool Start(Io& q, Backend& b, HANDLE owner, DWORD code, void* in, DWORD inSize,
    void* out, DWORD outSize)
{
    if (q.pending) return false;
    q.invoked = q.accepted = q.cancelled = false;
    q.error = b.Reset(q);
    if (q.error) return false;
    q.owner = owner; q.bytes = 0; q.ov = {}; q.ov.hEvent = q.event;
    q.pending = true; q.invoked = true;
    DWORD e = b.Submit(q, code, in, inSize, out, outSize);
    if (e != ERROR_SUCCESS && e != ERROR_IO_PENDING) {
        q.pending = false; q.error = e; return false;
    }
    q.accepted = true;
    q.error = 0;
    if (e == ERROR_SUCCESS) (void)Poll(q, b);
    return q.error == ERROR_SUCCESS;
}
template<class Backend>
inline void Cancel(Io& q, Backend& b, Result& r)
{
    if (!q.pending || q.cancelled) return;
    q.cancelled = true; ++r.cancel_calls;
    DWORD e = b.Cancel(q);
    if (e == ERROR_NOT_FOUND) ++r.cancel_not_found;
    else if (e && !r.cancel_error) r.cancel_error = e;
    // Neither success nor NOT_FOUND changes pending. Only Poll can retire it.
}

struct IntersectionInput { KSP_PIN pin {}; KSMULTIPLE_ITEM list {}; KSDATARANGE_AUDIO range {}; };
static_assert(offsetof(IntersectionInput, range) == sizeof(KSP_PIN) + sizeof(KSMULTIPLE_ITEM));
static_assert(offsetof(IntersectionInput, range) % 8 == 0);
struct Control {
    Io io;
    IntersectionInput input {};
    KSSTATE state = KSSTATE_STOP;
    std::array<ULONGLONG, PropertyLimit / sizeof(ULONGLONG)> output {};
    BYTE* Data() { return reinterpret_cast<BYTE*>(output.data()); }
};
inline bool PreparationRequest(ULONG pin, ULONG property, IntersectionInput& in, DWORD& bytes)
{
    if ((pin != 3 && pin != 0) ||
        (property != KSPROPERTY_PIN_MEDIUMS && property != KSPROPERTY_PIN_DATAINTERSECTION)) return false;
    in = {};
    in.pin.Property = { PinSet, property, KSPROPERTY_TYPE_GET };
    in.pin.PinId = pin;
    bytes = sizeof(KSP_PIN);
    if (property == KSPROPERTY_PIN_DATAINTERSECTION) {
        bytes = sizeof(in);
        in.list = { sizeof(KSMULTIPLE_ITEM) + sizeof(KSDATARANGE_AUDIO), 1 };
        in.range.DataRange.FormatSize = sizeof(KSDATARANGE_AUDIO);
        in.range.DataRange.MajorFormat = AudioFormat;
        in.range.DataRange.SubFormat = PcmFormat;
        in.range.DataRange.Specifier = WaveSpecifier;
        in.range.MaximumChannels = 1;
        in.range.MinimumBitsPerSample = in.range.MaximumBitsPerSample = 16;
        in.range.MinimumSampleFrequency = in.range.MaximumSampleFrequency = 16000;
    }
    return true;
}
inline bool ReturnedMedium(BYTE const* data, size_t size, KSPIN_MEDIUM& medium)
{
    KSMULTIPLE_ITEM h {};
    if (size > PropertyLimit || !CopyAt(data, size, 0, h) || h.Size != size || !h.Count ||
        h.Count > (size - sizeof(h)) / sizeof(KSPIN_MEDIUM) ||
        sizeof(h) + size_t(h.Count) * sizeof(KSPIN_MEDIUM) != size) return false;
    // Preserve the first advertised medium; refuse private transports.
    return CopyAt(data, size, sizeof(h), medium) && medium.Flags == 0 &&
        Equal(medium.Set, StandardMedium) && medium.Id == KSMEDIUM_TYPE_ANYINSTANCE;
}
inline bool ConfirmedPcm(BYTE const* data, size_t size)
{
    KSDATAFORMAT f {}; WAVEFORMATEX w {};
    if (size > sizeof(KSDATAFORMAT_WAVEFORMATEXTENSIBLE) || !CopyAt(data, size, 0, f) ||
        f.FormatSize != size || f.Flags || f.Reserved || f.SampleSize != 2 ||
        !Equal(f.MajorFormat, AudioFormat) || !Equal(f.SubFormat, PcmFormat) ||
        !Equal(f.Specifier, WaveSpecifier) || !CopyAt(data, size, sizeof(f), w) ||
        w.nChannels != 1 || w.wBitsPerSample != 16 || w.nSamplesPerSec != 16000 ||
        w.nBlockAlign != 2 || w.nAvgBytesPerSec != 32000) return false;
    if (w.wFormatTag == WAVE_FORMAT_PCM && w.cbSize == 0 &&
        size == sizeof(KSDATAFORMAT_WAVEFORMATEX)) return true;
    WAVEFORMATEXTENSIBLE x {};
    return w.wFormatTag == WAVE_FORMAT_EXTENSIBLE && w.cbSize == 22 &&
        size == sizeof(KSDATAFORMAT_WAVEFORMATEXTENSIBLE) && CopyAt(data, size, sizeof(f), x) &&
        x.Samples.wValidBitsPerSample == 16 && Equal(x.SubFormat, PcmFormat) &&
        (x.dwChannelMask == 0 || x.dwChannelMask == KSAUDIO_SPEAKER_MONO);
}
struct PreparedPin { std::vector<ULONGLONG> storage; };
inline bool ConnectPacket(ULONG pin, KSPIN_MEDIUM const& medium, BYTE const* format,
    size_t size, PreparedPin& prepared)
{
    if ((pin != 3 && pin != 0) || medium.Flags || !Equal(medium.Set, StandardMedium) ||
        medium.Id != KSMEDIUM_TYPE_ANYINSTANCE || !ConfirmedPcm(format, size)) return false;
    prepared.storage.assign((sizeof(KSPIN_CONNECT) + size + 7) / 8, 0);
    auto c = reinterpret_cast<KSPIN_CONNECT*>(prepared.storage.data());
    c->Interface = { StandardInterface, KSINTERFACE_STANDARD_STREAMING, 0 };
    c->Medium = medium; c->PinId = pin; c->PinToHandle = nullptr;
    c->Priority = { KSPRIORITY_NORMAL, 1 };
    memcpy(reinterpret_cast<BYTE*>(c) + sizeof(*c), format, size);
    return true;
}

enum class FramingReason : unsigned {
    None, Malformed, MultipleProfiles, Memory, Flags, Compression, Alignment, Range, Size
};
struct Framing { DWORD bytes = 0, mask = 0; };
inline bool ValidMask(ULONG mask)
{
    return mask <= MaxAlignmentMask && (mask & (mask + 1)) == 0;
}
inline bool ValidRange(KS_FRAMING_RANGE const& v)
{
    if (v.MinFrameSize > v.MaxFrameSize) return false;
    // SDK DECLARE_SIMPLE_FRAMING_EX uses step=1 even for fixed-size ranges.
    if (v.MinFrameSize == v.MaxFrameSize) return v.Stepping <= 1;
    return v.Stepping != 0 && v.Stepping <= v.MaxFrameSize - v.MinFrameSize;
}
inline bool InRange(ULONG size, KS_FRAMING_RANGE const& v)
{
    return size >= v.MinFrameSize && size <= v.MaxFrameSize &&
        (v.MinFrameSize == v.MaxFrameSize || (size - v.MinFrameSize) % v.Stepping == 0);
}
inline FramingReason ParseEx(BYTE const* data, size_t size, Framing& out)
{
    KSALLOCATOR_FRAMING_EX f {};
    constexpr size_t base = offsetof(KSALLOCATOR_FRAMING_EX, FramingItem);
    if (size > PropertyLimit || !CopyAt(data, size, 0, f) || !f.CountItems ||
        f.CountItems > (size - base) / sizeof(KS_FRAMING_ITEM) ||
        base + size_t(f.CountItems) * sizeof(KS_FRAMING_ITEM) != size)
        return FramingReason::Malformed;
    if (f.CountItems != 1) return FramingReason::MultipleProfiles;
    if (f.PinFlags || f.PinWeight) return FramingReason::Flags;
    if (f.OutputCompression.RatioNumerator != 1 || f.OutputCompression.RatioDenominator != 1 ||
        f.OutputCompression.RatioConstantMargin) return FramingReason::Compression;
    auto const& a = f.FramingItem[0];
    constexpr GUID nonpaged{STATIC_KSMEMORY_TYPE_KERNEL_NONPAGED};
    // Only the observed advisory nonpaged system pool; mandatory/custom allocation is not supported.
    const bool advisoryPool = Equal(a.MemoryType,nonpaged) &&
        a.Flags == (KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY | KSALLOCATOR_REQUIREMENTF_PREFERENCES_ONLY);
    if ((!advisoryPool && !Equal(a.MemoryType, NullGuid) && !Equal(a.MemoryType, SystemMemory) &&
        !Equal(a.MemoryType, UserMemory)) || !Equal(a.BusType, NullGuid))
        return FramingReason::Memory;
    constexpr ULONG allowed = KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY |
        KSALLOCATOR_REQUIREMENTF_FRAME_INTEGRITY | KSALLOCATOR_REQUIREMENTF_PREFERENCES_ONLY |
        KSALLOCATOR_FLAG_CAN_ALLOCATE;
    // Do not interpret the ambiguous 0x10 partial-read/custom-allocation flag.
    if (a.MemoryFlags || a.BusFlags || (a.Flags & ~allowed)) return FramingReason::Flags;
    if (!ValidMask(a.FileAlignment)) return FramingReason::Alignment;
    if (!ValidRange(a.PhysicalRange) || !ValidRange(a.FramingRange.Range)) return FramingReason::Range;
    // One outstanding frame never exceeds a nonzero Frames maximum.
    ULONG chosen = 0;
    for (ULONG n = 2; n <= FrameLimit; n += 2) {
        if (!InRange(n, a.PhysicalRange) || !InRange(n, a.FramingRange.Range)) continue;
        chosen = n;
        if (n >= PreferredFrame) break;
    }
    if (!chosen) return FramingReason::Size;
    out = { chosen, a.FileAlignment };
    return FramingReason::None;
}
inline FramingReason ParseLegacy(BYTE const* data, size_t size, Framing& out)
{
    KSALLOCATOR_FRAMING f {};
    if (size != sizeof(f) || !CopyAt(data, size, 0, f) || f.Reserved) return FramingReason::Malformed;
    constexpr ULONG allowed = KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY |
        KSALLOCATOR_REQUIREMENTF_FRAME_INTEGRITY | KSALLOCATOR_REQUIREMENTF_PREFERENCES_ONLY;
    if (!(f.RequirementsFlags & KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY)) return FramingReason::Memory;
    if (f.RequirementsFlags & ~allowed) return FramingReason::Flags;
    // Known paged/nonpaged system-pool descriptors only. No allocator is created:
    // standard streaming probes/locks the supplied user buffer (KsProbeStreamIrp).
    if (f.PoolType != 0 && f.PoolType != 1) return FramingReason::Memory;
    if (!ValidMask(f.FileAlignment)) return FramingReason::Alignment;
    ULONG bytes = f.FrameSize ? f.FrameSize : PreferredFrame;
    if (bytes < 2 || bytes > FrameLimit || bytes % 2) return FramingReason::Size;
    out = { bytes, f.FileAlignment }; // Frames=0 and FrameSize=0 mean no requirement.
    return FramingReason::None;
}
inline bool LegacyFallback(DWORD error) { return error == ERROR_NOT_SUPPORTED; }
// The pin publishes no allocator framing at all (observed on the HFP render pin 0).
inline bool FramingAbsent(DWORD error)
{
    return error == ERROR_NOT_FOUND || error == ERROR_SET_NOT_FOUND || error == ERROR_NOT_SUPPORTED;
}

struct Packet {
    Io io;
    KSSTREAM_HEADER header {};
    std::vector<ULONGLONG> storage;
    int16_t* data = nullptr;
    DWORD capacity = 0, mask = 0;
    bool ready = false, rendered = false;
    ~Packet() {
        if (!storage.empty()) SecureZeroMemory(storage.data(), storage.size() * sizeof(ULONGLONG));
    }
    void Allocate(Framing const& f)
    {
        capacity = f.bytes; mask = f.mask;
        storage.assign((size_t(capacity) + (std::max)(mask, 1UL) + 7) / 8, 0);
        uintptr_t p = reinterpret_cast<uintptr_t>(storage.data());
        uintptr_t m = (std::max)(uintptr_t(mask), uintptr_t(1));
        data = reinterpret_cast<int16_t*>((p + m) & ~m);
    }
    bool Aligned() const
    {
        return data && ValidMask(mask) && capacity >= 2 && capacity <= FrameLimit &&
            capacity % 2 == 0 && (reinterpret_cast<uintptr_t>(data) & (mask | 1UL)) == 0 &&
            reinterpret_cast<BYTE const*>(data) >= reinterpret_cast<BYTE const*>(storage.data()) &&
            reinterpret_cast<BYTE const*>(data) + capacity <=
                reinterpret_cast<BYTE const*>(storage.data()) + storage.size() * sizeof(ULONGLONG);
    }
    void Prepare()
    {
        header = {};
        header.Size = sizeof(header);
        header.PresentationTime.Numerator = header.PresentationTime.Denominator = 1;
        header.FrameExtent = capacity; header.Data = data;
        header.DataUsed = 0;
        ready = false;
    }
};
inline bool ReadValid(Packet const& p, DWORD headerBytes)
{
    constexpr ULONG knownFlags = KSSTREAM_HEADER_OPTIONSF_TIMEVALID |
        KSSTREAM_HEADER_OPTIONSF_DURATIONVALID | KSSTREAM_HEADER_OPTIONSF_SPLICEPOINT |
        KSSTREAM_HEADER_OPTIONSF_PREROLL | KSSTREAM_HEADER_OPTIONSF_ENDOFSTREAM;
    return p.Aligned() && headerBytes == sizeof(KSSTREAM_HEADER) &&
        p.header.Size == sizeof(KSSTREAM_HEADER) && p.header.Data == p.data &&
        p.header.FrameExtent == p.capacity && p.header.DataUsed <= p.capacity &&
        p.header.DataUsed % 2 == 0 && p.header.TypeSpecificFlags == 0 &&
        (p.header.OptionsFlags & ~knownFlags) == 0;
}
inline bool MaySubmit(bool stopping, ULONGLONG now, std::optional<ULONGLONG> deadline,
    DWORD frameBytes, uint64_t submittedBytes, uint64_t maxBytes=MaxPcmBytes)
{
    if (stopping || !frameBytes || frameBytes > FrameLimit || frameBytes % 2) return false;
    if (!deadline) return true;
    return now < *deadline && submittedBytes <= maxBytes && frameBytes <= maxBytes - submittedBytes &&
        (ULONGLONG(frameBytes) + 31) / 32 <= *deadline - now;
}
inline bool ReadGapValid(ULONGLONG now, ULONGLONG previous)
{
    return now >= previous && now - previous < ReadStallMs;
}
inline constexpr std::array<KSSTATE, 4> Forward { KSSTATE_STOP, KSSTATE_ACQUIRE, KSSTATE_PAUSE, KSSTATE_RUN };
template<class Transition, class Queue>
bool StartCapture(Transition transition, Queue queue) {
    for (auto state : Forward) {
        if (state == KSSTATE_RUN && !queue()) return false;
        if (!transition(state)) return false;
    }
    return true;
}
inline KSSTATE Reverse(KSSTATE s)
{
    return s == KSSTATE_RUN ? KSSTATE_PAUSE : s == KSSTATE_PAUSE ? KSSTATE_ACQUIRE : KSSTATE_STOP;
}

struct Session {
    Result r;
    Hooks const& hooks;
    std::wstring target;
    Identity identity;
    Candidate selected;
    HANDLE filter = INVALID_HANDLE_VALUE;
    std::array<HANDLE, 2> pins { INVALID_HANDLE_VALUE, INVALID_HANDLE_VALUE };
    std::array<KSSTATE, 2> risk { KSSTATE_STOP, KSSTATE_STOP };
    std::array<bool, 2> stop_known {};
    std::array<PreparedPin, 2> prepared;
    Control filter_control;
    std::array<Control, 2> controls;
    Packet rx, tx;
    std::array<Packet, ReadDepth - 1> extra_rx;
    size_t rx_head = 0; // Oldest submitted capture read; KS completes reads in order.
    Packet& Rx(size_t i) { return i == 0 ? rx : extra_rx[i - 1]; }
    std::array<Packet, WriteDepth - 1> extra_tx;
    size_t tx_head = 0; // Oldest submitted render write.
    Packet& Tx(size_t i) { return i == 0 ? tx : extra_tx[i - 1]; }
    NativeIo native;
    std::optional<ULONGLONG> deadline;
    ULONGLONG last_read = 0, write_started = 0;
    uint64_t stream_started_us = 0, last_write_poll_us = 0, last_read_us = 0;
    bool stopping = false, unknown_handle = false, streaming = false;
    explicit Session(std::wstring const& t, Hooks const& h) : hooks(h), target(t) {}
    bool Fail(char const* status, DWORD error, bool continuityLost = true)
    {
        if (!stopping) { r.status = status; r.numeric_error = error ? error : ERROR_GEN_FAILURE; }
        if (continuityLost) r.receive_continuous = false;
        stopping = true;
        return false;
    }
    static uint64_t Micros()
    {
        LARGE_INTEGER now{}, freq{};
        QueryPerformanceCounter(&now); QueryPerformanceFrequency(&freq);
        return freq.QuadPart ? static_cast<uint64_t>(now.QuadPart * 1000000.0 / freq.QuadPart) : 0;
    }
    bool Permit()
    {
        if (stopping) return false;
        if (deadline && GetTickCount64() >= *deadline) return Fail("timeout", ERROR_TIMEOUT);
        if (streaming && !ReadGapValid(GetTickCount64(), last_read))
            return Fail("read-continuity-stall", ERROR_TIMEOUT);
        auto auth_start = Micros();
        bool authorized = false;
        try { authorized = hooks.authorized(); }
        catch (...) { return Fail("callback-exception", ERROR_UNHANDLED_EXCEPTION); }
        r.auth_us += Micros() - auth_start;
        if (!authorized) return Fail("authorization-stopped", ERROR_CANCELLED);
        // The hook may itself have blocked; recheck the deadline after it returns.
        if (deadline && GetTickCount64() >= *deadline) return Fail("timeout", ERROR_TIMEOUT);
        return !streaming || ReadGapValid(GetTickCount64(), last_read) ||
            Fail("read-continuity-stall", ERROR_TIMEOUT);
    }
    bool Event(Io& q)
    {
        q.event = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        return q.event || Fail("event-create-failed", LastError());
    }
    std::array<Io*, 5 + ReadDepth - 1 + WriteDepth - 1> Requests()
    {
        std::array<Io*, 5 + ReadDepth - 1 + WriteDepth - 1> all {
            &filter_control.io, &controls[1].io, &rx.io, &controls[0].io, &tx.io };
        for (size_t i = 0; i + 1 < ReadDepth; ++i) all[5 + i] = &extra_rx[i].io;
        for (size_t i = 0; i + 1 < WriteDepth; ++i) all[5 + ReadDepth - 1 + i] = &extra_tx[i].io;
        return all;
    }
    bool CanRelease()
    {
        if (unknown_handle) return false;
        for (Io* io : Requests()) if (io->pending) return false;
        return true;
    }
    bool Await(Io& q, bool cleanup, ULONGLONG until)
    {
        for (;;) {
            if (Poll(q, native)) return true;
            if (q.error) {
                if (!cleanup) Fail("io-completion-unknown", q.error);
                return false;
            }
            if (!cleanup && !Permit()) return false;
            ULONGLONG now = GetTickCount64();
            if (now >= until) {
                if (!cleanup) Fail("io-timeout", ERROR_TIMEOUT);
                return false;
            }
            DWORD wait = WaitForSingleObject(q.event, static_cast<DWORD>((std::min)(until - now, 10ULL)));
            if (wait != WAIT_OBJECT_0 && wait != WAIT_TIMEOUT) {
                DWORD e = wait == WAIT_FAILED ? LastError() : ERROR_INVALID_DATA;
                if (!cleanup) Fail("wait-failed", e);
                else if (!r.cleanup_error) r.cleanup_error = e;
                return false;
            }
        }
    }
    ULONGLONG ControlDeadline() const
    {
        auto until = GetTickCount64() + ControlMs;
        return deadline ? (std::min)(*deadline, until) : until;
    }
    bool Get(Control& c, HANDLE h, DWORD inputBytes)
    {
        if (c.io.pending) return Fail("control-still-pending", ERROR_IO_INCOMPLETE);
        if (!Permit()) return false;
        c.output.fill(0);
        ++r.get_calls;
        if (!Start(c.io, native, h, IOCTL_KS_PROPERTY, &c.input, inputBytes, c.Data(), PropertyLimit))
            return false;
        ULONGLONG end = ControlDeadline();
        if (!Await(c.io, false, end) || c.io.error) return false;
        if (c.io.bytes > PropertyLimit) return Fail("property-length-unknown", ERROR_INVALID_DATA);
        return Permit();
    }
    bool Preparation(size_t slot)
    {
        if (slot != 1 && !(slot == 0 && hooks.render)) return Fail("internal-request", ERROR_INVALID_PARAMETER);
        ULONG pin = slot ? 3UL : 0UL;
        DWORD size = 0; KSPIN_MEDIUM medium {};
        auto& c = filter_control;
        r.stage = "mediums-pin3";
        if (!PreparationRequest(pin, KSPROPERTY_PIN_MEDIUMS, c.input, size))
            return Fail("internal-request", ERROR_INVALID_PARAMETER);
        if (!Get(c, filter, size)) return Fail("medium-get-unknown", c.io.error);
        if (!ReturnedMedium(c.Data(), c.io.bytes, medium)) return Fail("medium-unknown", ERROR_NOT_SUPPORTED);
        r.stage = "intersection-pin3";
        if (!PreparationRequest(pin, KSPROPERTY_PIN_DATAINTERSECTION, c.input, size))
            return Fail("internal-request", ERROR_INVALID_PARAMETER);
        if (!Get(c, filter, size)) return Fail("intersection-get-unknown", c.io.error);
        if (!ConnectPacket(pin, medium, c.Data(), c.io.bytes, prepared[slot]))
            return Fail("format-unknown", ERROR_INVALID_DATA);
        return true;
    }
    bool FramingFor(size_t slot)
    {
        if (slot != 1 && !(slot == 0 && hooks.render)) return Fail("internal-request", ERROR_INVALID_PARAMETER);
        r.stage = slot ? "framing-pin3" : "framing-pin0";
        auto& c = controls[slot];
        c.input = {};
        c.input.pin.Property = { ConnectionSet, KSPROPERTY_CONNECTION_ALLOCATORFRAMING_EX, KSPROPERTY_TYPE_GET };
        // Render only: with no published framing, write frames shaped like the
        // already validated capture frames of the same HFP stream (pin 3).
        auto shared = [&]() {
            if (slot || !rx.Aligned()) return false;
            for (size_t i = 0; i < WriteDepth; ++i) {
                Tx(i).Allocate({ RenderBytes, rx.mask });
                if (!Tx(i).Aligned()) return false;
            }
            return true;
        };
        bool ex = Get(c, pins[slot], sizeof(KSPROPERTY));
        if (!ex) {
            if (stopping || c.io.pending) return Fail("framing-get-unknown", c.io.error);
            if (!LegacyFallback(c.io.error)) {
                if (FramingAbsent(c.io.error) && shared()) return true;
                return Fail("framing-get-unknown", c.io.error);
            }
            c.input.pin.Property.Id = KSPROPERTY_CONNECTION_ALLOCATORFRAMING;
            if (!Get(c, pins[slot], sizeof(KSPROPERTY))) {
                if (!stopping && !c.io.pending && FramingAbsent(c.io.error) && shared()) return true;
                return Fail("framing-get-unknown", c.io.error);
            }
        }
        Framing f;
        FramingReason reason = ex ? ParseEx(c.Data(), c.io.bytes, f) : ParseLegacy(c.Data(), c.io.bytes, f);
        if (reason != FramingReason::None) {
            r.framing_reason = static_cast<unsigned>(reason);
            return Fail("framing-unknown", reason == FramingReason::Malformed ? ERROR_INVALID_DATA : ERROR_NOT_SUPPORTED);
        }
        if (slot) r.pin3_frame_bytes = f.bytes; // As published, before resizing.
        f.bytes = slot ? (std::max)(f.bytes, CaptureBytes) : RenderBytes;
        Packet& packet = slot ? rx : tx;
        packet.Allocate(f);
        if (!packet.Aligned()) return Fail("buffer-alignment-unknown", ERROR_INVALID_DATA);
        // Read and write queues may differ in depth (distinct array types).
        for (size_t i = 1; i < (slot ? ReadDepth : WriteDepth); ++i) {
            Packet& more = slot ? Rx(i) : Tx(i);
            more.Allocate(f);
            if (!more.Aligned()) return Fail("buffer-alignment-unknown", ERROR_INVALID_DATA);
        }
        return true;
    }
    bool State(size_t slot, KSSTATE state, bool cleanup, ULONGLONG end)
    {
        if (slot != 1 && !(slot == 0 && hooks.render)) return false;
        auto& c = controls[slot];
        if (c.io.pending) {
            if (cleanup && !r.cleanup_error) r.cleanup_error = ERROR_IO_INCOMPLETE;
            return false;
        }
        if (cleanup) {
            if (GetTickCount64() >= end) {
                if (!r.cleanup_error) r.cleanup_error = ERROR_TIMEOUT;
                return false;
            }
        } else if (!Permit()) return false;
        c.input = {};
        c.input.pin.Property = { ConnectionSet, KSPROPERTY_CONNECTION_STATE, KSPROPERTY_TYPE_SET };
        c.state = state;
        if (!cleanup) risk[slot] = state;
        stop_known[slot] = false;
        ++r.state_sets;
        bool issued = Start(c.io, native, pins[slot], IOCTL_KS_PROPERTY,
            &c.input, sizeof(KSPROPERTY), &c.state, sizeof(c.state));
        bool ok = issued && Await(c.io, cleanup, end) && !c.io.error;
        if (ok) {
            ++r.state_completed;
            unsigned& mask = cleanup ? r.pin3_reverse_mask : r.pin3_state_mask;
            if (slot) mask |= 1U << static_cast<unsigned>(state);
            stop_known[slot] = state == KSSTATE_STOP;
        } else if (cleanup) {
            if (!r.cleanup_error) r.cleanup_error = c.io.error ? c.io.error : ERROR_TIMEOUT;
        } else Fail("state-set-unknown", c.io.error);
        return ok;
    }

    struct Property {
        ULONG count = 0; DEVPROPERTY const* data = nullptr;
        ~Property() { if (data) DevFreeObjectProperties(count, data); }
        bool One(Session& s, DEV_OBJECT_TYPE kind, std::wstring const& id, DEVPROPKEY const& key)
        {
            if (!s.Permit()) return false;
            DEVPROPCOMPKEY request { key, DEVPROP_STORE_SYSTEM, nullptr };
            HRESULT hr = DevGetObjectProperties(kind, id.c_str(), 0, 1, &request, &count, &data);
            return SUCCEEDED(hr) && count == 1 && data && IsEqualDevPropKey(data[0].CompKey.Key, key) &&
                data[0].CompKey.Store == DEVPROP_STORE_SYSTEM &&
                (!data[0].CompKey.LocaleName || !data[0].CompKey.LocaleName[0]);
        }
    };
    bool StringProperty(DEV_OBJECT_TYPE kind, std::wstring const& id, DEVPROPKEY const& key, std::wstring& out)
    {
        Property p;
        return p.One(*this, kind, id, key) && ReadString(p.data[0].Type, p.data[0].BufferSize, p.data[0].Buffer, out);
    }
    bool Container(std::wstring const& id, GUID& out)
    {
        Property p;
        return p.One(*this, DevObjectTypeDevice, id, ContainerKey) &&
            ReadGuid(p.data[0].Type, p.data[0].BufferSize, p.data[0].Buffer, out);
    }
    bool TrueProperty(DEV_OBJECT_TYPE kind, std::wstring const& id, DEVPROPKEY const& key)
    {
        Property p;
        return p.One(*this, kind, id, key) && p.data[0].Type == DEVPROP_TYPE_BOOLEAN &&
            p.data[0].BufferSize == sizeof(DEVPROP_BOOLEAN) && p.data[0].Buffer &&
            *static_cast<DEVPROP_BOOLEAN const*>(p.data[0].Buffer) == DEVPROP_TRUE;
    }
    bool TargetIdentity(Identity& out)
    {
        std::wstring service, inf;
        return StringProperty(DevObjectTypeDeviceInterface, target, Instance, out.instance) &&
            Container(out.instance, out.container) && TrueProperty(DevObjectTypeDevice, out.instance, Present) &&
            StringProperty(DevObjectTypeDevice, out.instance, Service, service) &&
            StringProperty(DevObjectTypeDevice, out.instance, Inf, inf) &&
            TargetRole(service, inf);
    }
    bool ChildIdentity(std::wstring const& instance)
    {
        GUID container {}; std::wstring service, inf;
        return Container(instance, container) && SameContainer(container, identity.container) &&
            TrueProperty(DevObjectTypeDevice, instance, Present) &&
            StringProperty(DevObjectTypeDevice, instance, Service, service) &&
            StringProperty(DevObjectTypeDevice, instance, Inf, inf) && ChildRole(service, inf) &&
            ReachesTarget(instance, identity.instance, [this](std::wstring const& node, std::wstring& parent) {
                return StringProperty(DevObjectTypeDevice, node, Parent, parent);
            });
    }
    bool Node(std::wstring const& a, std::wstring const& b, DEVINST node)
    {
        return SameFilterNode(a, b, node, [this](std::wstring const& id, DEVINST& value) {
            if (!Permit()) return false;
            std::wstring opaque = id;
            return CM_Locate_DevNodeW(&value, opaque.data(), CM_LOCATE_DEVNODE_NORMAL) == CR_SUCCESS;
        });
    }
    bool Revalidate()
    {
        Identity current; std::wstring mapped;
        return TargetIdentity(current) && SameIdentity(current, identity) &&
            StringProperty(DevObjectTypeDeviceInterface, selected.path, Instance, mapped) &&
            Node(selected.instance, mapped, selected.node) &&
            TrueProperty(DevObjectTypeDeviceInterface, selected.path, Enabled) &&
            ChildIdentity(selected.instance) && Permit();
    }
    bool Enumerate()
    {
        if (!Permit()) return false;
        struct InfoSet {
            HDEVINFO value;
            Result& report;
            ~InfoSet() {
                if (value != INVALID_HANDLE_VALUE && !SetupDiDestroyDeviceInfoList(value) && !report.cleanup_error)
                    report.cleanup_error = LastError();
            }
        } set { SetupDiGetClassDevsW(&AudioCategory, nullptr, nullptr, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE), r };
        if (set.value == INVALID_HANDLE_VALUE) return Fail("device-set-unknown", LastError());
        std::vector<Candidate> candidates;
        for (DWORD i = 0;; ++i) {
            if (!Permit()) return false;
            SP_DEVINFO_DATA device {}; device.cbSize = sizeof(device);
            if (!SetupDiEnumDeviceInfo(set.value, i, &device)) {
                DWORD e = GetLastError();
                if (e == ERROR_NO_MORE_ITEMS) break;
                return Fail("device-enumeration-unknown", e);
            }
            GUID container {}; DEVPROPTYPE type = DEVPROP_TYPE_EMPTY; DWORD bytes = 0;
            if (!Permit()) return false;
            if (!SetupDiGetDevicePropertyW(set.value, &device, &ContainerKey, &type,
                reinterpret_cast<BYTE*>(&container), sizeof(container), &bytes, 0) ||
                !ReadGuid(type, bytes, &container, container)) return Fail("container-unknown", ERROR_INVALID_DATA);
            if (!SameContainer(container, identity.container)) continue;
            std::array<wchar_t, 4096> instance {};
            if (!Permit()) return false;
            if (!SetupDiGetDevicePropertyW(set.value, &device, &Instance, &type,
                reinterpret_cast<BYTE*>(instance.data()), sizeof(instance), &bytes, 0))
                return Fail("instance-unknown", LastError());
            std::wstring instanceId, service, inf;
            if (!ReadString(type, bytes, instance.data(), instanceId) ||
                !StringProperty(DevObjectTypeDevice, instanceId, Service, service) ||
                !StringProperty(DevObjectTypeDevice, instanceId, Inf, inf))
                return Fail("role-unknown", ERROR_INVALID_DATA);
            if (OtherAudio(service, inf)) continue;
            if (!ChildIdentity(instanceId)) return Fail("hf-child-unverified", ERROR_INVALID_DATA);
            for (DWORD j = 0;; ++j) {
                if (!Permit()) return false;
                SP_DEVICE_INTERFACE_DATA item {}; item.cbSize = sizeof(item);
                if (!SetupDiEnumDeviceInterfaces(set.value, &device, &AudioCategory, j, &item)) {
                    DWORD e = GetLastError();
                    if (e == ERROR_NO_MORE_ITEMS) break;
                    return Fail("interface-enumeration-unknown", e);
                }
                if (!Equal(item.InterfaceClassGuid, AudioCategory) || !(item.Flags & SPINT_ACTIVE) ||
                    (item.Flags & SPINT_REMOVED)) return Fail("interface-inactive-unknown", ERROR_INVALID_DATA);
                std::vector<ULONGLONG> buffer(PropertyLimit / sizeof(ULONGLONG));
                auto detail = reinterpret_cast<SP_DEVICE_INTERFACE_DETAIL_DATA_W*>(buffer.data());
                detail->cbSize = sizeof(*detail);
                DWORD required = 0; SP_DEVINFO_DATA returned {}; returned.cbSize = sizeof(returned);
                if (!Permit()) return false;
                if (!SetupDiGetDeviceInterfaceDetailW(set.value, &item, detail, PropertyLimit, &required, &returned))
                    return Fail("interface-detail-unknown", LastError());
                constexpr size_t offset = offsetof(SP_DEVICE_INTERFACE_DETAIL_DATA_W, DevicePath);
                if (returned.DevInst != device.DevInst || required < offset + 4 || required > PropertyLimit ||
                    (required - offset) % 2) return Fail("interface-association-unknown", ERROR_INVALID_DATA);
                auto end = wmemchr(detail->DevicePath, L'\0', (required - offset) / 2);
                if (!end || end == detail->DevicePath) return Fail("interface-path-unknown", ERROR_INVALID_DATA);
                Candidate candidate { std::wstring(detail->DevicePath, static_cast<size_t>(end - detail->DevicePath)),
                    instanceId, returned.DevInst };
                std::wstring mapped;
                if (!StringProperty(DevObjectTypeDeviceInterface, candidate.path, Instance, mapped) ||
                    !Node(candidate.instance, mapped, candidate.node) ||
                    !TrueProperty(DevObjectTypeDeviceInterface, candidate.path, Enabled) ||
                    !AddUnique(candidates, candidate)) return Fail("filter-identity-unknown", ERROR_INVALID_DATA);
            }
        }
        if (candidates.size() != 1) return Fail("filter-count-unknown", ERROR_NOT_FOUND);
        selected = std::move(candidates[0]);
        return true;
    }

    bool Open()
    {
        deadline = GetTickCount64() + MediaMs; // Separate bounded preparation clock.
        r.stage = "target";
        if (!Permit() || !TargetIdentity(identity)) return Fail("target-unverified", ERROR_INVALID_DATA);
        r.stage = "enumerate";
        if (!Enumerate()) return false;
        if (r.cleanup_error) return Fail("metadata-cleanup-unknown", r.cleanup_error);
        r.stage = "revalidate";
        if (!Revalidate()) return Fail("target-changed-unknown", ERROR_INVALID_DATA);
        r.target_bound = true;
        for (Io* io : Requests()) if (!Event(*io)) return false;
        r.stage = "filter-open";
        if (!Permit()) return false;
        filter = CreateFileW(selected.path.c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE,
            nullptr, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, nullptr);
        if (!ValidHandle(filter)) return Fail("filter-open-unknown", LastError());
        if (!Revalidate()) return Fail("target-changed-unknown", ERROR_INVALID_DATA);
        for (size_t slot = hooks.render ? 0 : 1; slot <= 1; ++slot) {
            if (!Preparation(slot)) return false;
            r.stage = slot ? "create-pin3" : "create-pin0";
            if (!Revalidate()) return Fail("target-changed-unknown", ERROR_INVALID_DATA);
            if (!Permit()) return false;
            HANDLE returned = INVALID_HANDLE_VALUE;
            // Public client precedent, not a Microsoft async-handle guarantee:
            // PortAudio v19.7.0 pa_win_wdmks.c:2123,2943,5404,5432.
            // https://github.com/PortAudio/portaudio/blob/v19.7.0/src/hostapi/wdmks/pa_win_wdmks.c
            // DesiredAccess contains access rights only; no FILE_FLAG_*.
            DWORD error = KsCreatePin(filter, reinterpret_cast<KSPIN_CONNECT*>(prepared[slot].storage.data()),
                slot ? GENERIC_READ : GENERIC_WRITE, &returned);
            if (slot) r.pin3_create_error = error;
            if (error) {
                if (ValidHandle(returned)) unknown_handle = true; // Not a documented owned handle.
                return Fail(error == ERROR_BUSY || error == ERROR_SHARING_VIOLATION ?
                    "pin-busy-unknown" : "pin-create-unknown", error);
            }
            if (!ValidHandle(returned) || returned == filter || (slot && returned == pins[0])) {
                unknown_handle = true;
                return Fail("pin-handle-unknown", ERROR_INVALID_HANDLE);
            }
            pins[slot] = returned;
        }
        r.receive_pin_created = true;
        r.stage = "post-create-revalidate";
        if (!Revalidate()) return Fail("target-changed-unknown", ERROR_INVALID_DATA);
        if (!FramingFor(1) || (hooks.render && !FramingFor(0))) return false;
        if (hooks.stream_ms) deadline = GetTickCount64() + hooks.stream_ms;
        else deadline.reset(); // Normal duplex reception with no elapsed limit.
        if (!StartCapture([&](KSSTATE state) {
            r.stage = state == KSSTATE_STOP ? "state-stop" : state == KSSTATE_ACQUIRE ? "state-acquire" :
                state == KSSTATE_PAUSE ? "state-pause" : "state-run";
            return (!hooks.render || State(0, state, false, ControlDeadline())) &&
                State(1, state, false, ControlDeadline());
        }, [&] { r.stage = "prime-read"; return SubmitRead() && (!hooks.render || WritePacket(native,true)); })) return false;
        last_read = GetTickCount64();
        stream_started_us = Micros();
        streaming = true;
        if (hooks.render && (!Permit() || !hooks.output_ready || !hooks.output_ready()))
            return Fail("output-not-ready",ERROR_CANCELLED);
        return Permit();
    }
    template<class Backend> bool Receive(Backend& backend)
    {
        // Every completed read, oldest first (KS completes in order); SubmitRead
        // then re-queues the freed reads at the tail in the same order.
        for (size_t k = 0; k < ReadDepth; ++k) {
            Packet& cur = Rx(rx_head);
            if (!cur.ready) return true;
            if (!Poll(cur.io, backend)) return !cur.io.error || Fail("read-completion-unknown", cur.io.error);
            cur.ready = false;
            if (Rx((rx_head + 1) % ReadDepth).ready) rx_head = (rx_head + 1) % ReadDepth;
            if (cur.io.error) return Fail("read-completion-unknown", cur.io.error);
            if (!ReadValid(cur, cur.io.bytes)) return Fail("read-header-unknown", ERROR_INVALID_DATA);
            ++r.read_completed;
            auto read_us = Micros();
            if (last_read_us) {
                auto gap = read_us - last_read_us;
                r.read_gap_max_us = (std::max)(r.read_gap_max_us, gap);
                if (gap >= ReadLateUs) ++r.read_late;
            }
            last_read_us = read_us;
            uint64_t samples = cur.header.DataUsed / 2;
            if (hooks.stream_ms && samples > hooks.stream_ms*16ULL - r.received_samples)
                return Fail("read-budget-ended", ERROR_TIMEOUT);
            if (!samples) return Fail("read-empty-unknown", ERROR_NO_DATA);
            if (!ReadGapValid(GetTickCount64(), last_read)) return Fail("read-continuity-stall", ERROR_TIMEOUT);
            if (!Permit()) return false;
            r.received_samples += samples;
            r.receive_continuous = true;
            last_read = GetTickCount64();
            try {
                auto hook_start = Micros();
                bool keep = hooks.receive(cur.data, static_cast<size_t>(samples));
                r.receive_hook_us += Micros() - hook_start;
                if (!ReadGapValid(GetTickCount64(), last_read)) return Fail("read-continuity-stall", ERROR_TIMEOUT);
                if (!keep) return Fail("receive-stopped", ERROR_CANCELLED, false);
            } catch (...) { return Fail("callback-exception", ERROR_UNHANDLED_EXCEPTION); }
            if (!Permit()) return false;
            if (cur.header.OptionsFlags & KSSTREAM_HEADER_OPTIONSF_ENDOFSTREAM)
                return Fail("read-end-of-stream", ERROR_NO_MORE_ITEMS);
        }
        return true;
    }
    bool Receive() { return Receive(native); }
    template<class Backend> bool SubmitRead(Backend& backend)
    {
        // Prime: all reads in index order (head 0). Steady state: the one just completed.
        for (size_t i = 0; i < ReadDepth; ++i) {
            size_t slot = (rx_head + i) % ReadDepth;
            // Unallocated extra slots exist only in synthetic single-buffer checks.
            if (Rx(slot).ready || !Rx(slot).Aligned()) continue;
            if (!SubmitOne(backend, Rx(slot))) return false;
        }
        return true;
    }
    template<class Backend> bool SubmitOne(Backend& backend, Packet& cur)
    {
        if (cur.ready) return true;
        if (!Permit()) return false;
        if (!MaySubmit(stopping, GetTickCount64(), deadline, cur.capacity, r.received_samples * 2,hooks.stream_ms*32ULL))
            return Fail("media-budget-ended", ERROR_TIMEOUT);
        cur.Prepare();
        // Raw DeviceIoControl: the read stream uses OutBuffer for the header;
        // the PCM buffer is Header.Data. Property requests instead use InBuffer.
        bool ok = Start(cur.io, backend, pins[1], IOCTL_KS_READ_STREAM, nullptr, 0, &cur.header, sizeof(cur.header));
        if (cur.io.invoked) ++r.read_submitted;
        cur.ready = cur.io.accepted;
        return ok || Fail("read-submit-unknown", cur.io.error);
    }
    bool SubmitRead() { return SubmitRead(native); }
    template<class Backend> bool WritePacket(Backend& backend,bool prime=false) {
        if (!hooks.render || !Permit()) return false;
        auto poll_us = Micros();
        if (last_write_poll_us)
            r.write_poll_gap_max_us = (std::max)(r.write_poll_gap_max_us, poll_us - last_write_poll_us);
        last_write_poll_us = poll_us;
        bool completed = false;
        // Completed writes, oldest first (KS completes in order).
        for (size_t k = 0; k < WriteDepth; ++k) {
            Packet& cur = Tx(tx_head);
            if (!cur.ready) break;
            if (!Poll(cur.io,backend)) {
                if (cur.io.error) return Fail("write-completion-unknown",cur.io.error);
                if (!deadline && GetTickCount64() - write_started >= ControlMs) return Fail("write-stall",ERROR_TIMEOUT);
                break;
            }
            // Like the hardware-proven read stream, a write stream returns the
            // KSSTREAM_HEADER output-buffer size, not the PCM byte count.
            if (cur.io.error || (cur.io.bytes!=sizeof(KSSTREAM_HEADER) && cur.io.bytes!=cur.capacity))
                return Fail("write-completion-unknown", cur.io.error ? cur.io.error : ERROR_INVALID_DATA);
            cur.ready=false;
            if (Tx((tx_head + 1) % WriteDepth).ready) tx_head = (tx_head + 1) % WriteDepth;
            write_started = GetTickCount64();
            ++r.write_completed;
            r.write_completed_bytes += cur.capacity;
            completed = true;
            // Prime silence never went through render, so it must not
            // acknowledge a later closing packet.
            if(cur.rendered && hooks.write_finished && (!Permit() || !hooks.write_finished()))
                return Fail("output-acknowledgment-stopped",ERROR_CANCELLED);
        }
        if (completed && !prime) {
            bool empty = true;
            for (size_t j = 0; j < WriteDepth; ++j) empty = empty && !Tx(j).ready;
            if (empty) ++r.write_empty_refills; // Observation, not proof of starvation.
        }
        // Refill every free write in queue order from the head. Unallocated
        // extra slots exist only in synthetic single-buffer checks.
        for (size_t i = 0; i < WriteDepth; ++i) {
            Packet& cur = Tx((tx_head + i) % WriteDepth);
            if (cur.ready || !cur.Aligned()) continue;
            if (!MaySubmit(stopping,GetTickCount64(),deadline,cur.capacity,r.write_bytes,hooks.stream_ms*32ULL))
                return Fail("media-budget-ended",ERROR_TIMEOUT);
            cur.Prepare();
            cur.header.DataUsed=cur.capacity;
            std::fill_n(cur.data,cur.capacity/2,int16_t{});
            auto render_start = Micros();
            if (!prime && !hooks.render(cur.data,cur.capacity/2)) return Fail("output-stopped",ERROR_CANCELLED);
            cur.rendered = !prime;
            r.render_hook_us += Micros() - render_start;
            if (!Permit()) return false;
            bool idle = true;
            for (size_t j = 0; j < WriteDepth; ++j) idle = idle && !Tx(j).ready;
            if (idle) write_started = GetTickCount64();
            bool ok=Start(cur.io,backend,pins[0],IOCTL_KS_WRITE_STREAM,nullptr,0,&cur.header,sizeof(cur.header));
            if (cur.io.invoked) {++r.write_submitted;r.write_bytes+=cur.capacity;}
            cur.ready=cur.io.accepted;
            if (!ok) return Fail("write-submit-unknown",cur.io.error);
        }
        return true;
    }
    DWORD StreamWaitHandles(std::array<HANDLE, 2>& events) {
        DWORD count = 0;
        if (Rx(rx_head).io.pending) events[count++] = Rx(rx_head).io.event;
        if (hooks.render && Tx(tx_head).io.pending) events[count++] = Tx(tx_head).io.event;
        return count;
    }
    void Loop()
    {
        r.stage = "stream";
        while (Permit()) {
            ++r.loops;
            if (!ReadGapValid(GetTickCount64(), last_read)) {
                Fail("read-continuity-stall", ERROR_TIMEOUT); break;
            }
            if (!Receive() || !SubmitRead() || (hooks.render && !WritePacket(native))) break;
            std::array<HANDLE, 2> events{};
            DWORD count = StreamWaitHandles(events);
            if (count) {
                auto wait_start = Micros();
                // Service completed output without waiting for the next capture
                // packet; retain the bounded wait and single owner thread.
                DWORD wait = WaitForMultipleObjects(count, events.data(), FALSE, 10);
                r.wait_us += Micros() - wait_start;
                if (wait != WAIT_TIMEOUT && wait >= WAIT_OBJECT_0 + count) {
                    Fail("stream-wait-unknown", wait == WAIT_FAILED ? LastError() : ERROR_INVALID_DATA);
                    break;
                }
            }
        }
    }
    void Cleanup()
    {
        stopping = true;
        r.cleanup_status = "draining";
        ULONGLONG end = GetTickCount64() + CleanupMs;
        auto requests = Requests();
        // CancelIoEx is a cancellation request, not a join or a release:
        // https://learn.microsoft.com/windows/win32/api/ioapiset/nf-ioapiset-cancelioex
        for (Io* io : requests) Cancel(*io, native, r);
        // Finish any earlier pin control before reusing that pin's dedicated
        // control request. Streams may remain pending while reverse SETs run.
        for (size_t slot = 0; slot <= 1; ++slot) {
            if (ValidHandle(pins[slot])) {
            auto& q = controls[slot].io;
            if (Await(q, true, end)) {
                KSSTATE next = Reverse(risk[slot]);
                for (;;) {
                    (void)State(slot, next, true, end);
                    if (q.pending || next == KSSTATE_STOP) break;
                    next = Reverse(next);
                }
            }
            }
        }
        for (Io* io : requests) {
            Cancel(*io, native, r); // Includes a newly pending teardown SET.
            (void)Await(*io, true, end);
        }
        bool terminal = true;
        for (Io* io : requests) terminal = terminal && !io->pending;
        r.stopped = (!ValidHandle(pins[1]) || stop_known[1]) &&
            (!ValidHandle(pins[0]) || stop_known[0]) && !unknown_handle;
        if (!terminal || unknown_handle) {
            r.cleanup_status = !terminal ? "pending-process-exit-required" : "handle-process-exit-required";
            r.cleanup_error = r.cleanup_error ? r.cleanup_error : (!terminal ? ERROR_TIMEOUT : ERROR_INVALID_HANDLE);
            r.process_exit_required = true;
            return; // Run retains the ENTIRE Session until native process exit.
        }
        auto close = [this](HANDLE& h) {
            if (!ValidHandle(h)) return;
            HANDLE owned = h; h = INVALID_HANDLE_VALUE; // No close retry.
            if (!CloseHandle(owned) && !r.cleanup_error) r.cleanup_error = LastError();
        };
        close(pins[1]); close(pins[0]); close(filter);
        for (Io* io : requests) close(io->event);
        if (r.cancel_error && !r.cleanup_error) r.cleanup_error = r.cancel_error;
        r.cleanup_confirmed = r.stopped && !r.cleanup_error;
        r.process_exit_required = !r.cleanup_confirmed;
        r.cleanup_status = r.cleanup_confirmed ? "terminal-stopped-closed" : "cleanup-unconfirmed";
    }
};

} // namespace detail

inline Result Run(std::wstring const& exactTarget, Hooks const& hooks)
{
    using namespace detail;
    Result rejected;
    rejected.status = "arguments-rejected";
    rejected.numeric_error = ERROR_INVALID_PARAMETER;
    rejected.cleanup_confirmed = true;
    if (!ValidTarget(exactTarget) || (!hooks.stream_ms && !(hooks.normal_duration && hooks.render)) ||
        (!hooks.normal_duration && hooks.stream_ms>515000) ||
        (!hooks.render && hooks.stream_ms>MediaMs) ||
        !hooks.authorized || !hooks.receive || bool(hooks.render)!=bool(hooks.output_ready)) return rejected;
    try {
        if (!hooks.authorized()) {
            rejected.status = "authorization-stopped"; rejected.numeric_error = ERROR_CANCELLED; return rejected;
        }
    } catch (...) {
        rejected.status = "callback-exception"; rejected.numeric_error = ERROR_UNHANDLED_EXCEPTION; return rejected;
    }
    if (Attempted.exchange(true)) {
        rejected.status = "process-attempt-consumed";
        rejected.numeric_error = ERROR_ALREADY_EXISTS;
        rejected.cleanup_confirmed = false; rejected.process_exit_required = true;
        return rejected;
    }
    Session* s = nullptr;
    try {
        s = new Session(exactTarget, hooks);
        if (s->Open()) s->Loop();
    } catch (std::bad_alloc const&) {
        if (s) s->Fail("allocation-failed", ERROR_NOT_ENOUGH_MEMORY);
        else { rejected.status = "allocation-failed"; rejected.numeric_error = ERROR_NOT_ENOUGH_MEMORY; }
    } catch (...) {
        if (s) s->Fail("internal-exception", ERROR_UNHANDLED_EXCEPTION);
        else { rejected.status = "internal-exception"; rejected.numeric_error = ERROR_UNHANDLED_EXCEPTION; }
    }
    if (!s) return rejected;
    if (s->stream_started_us) s->r.stream_ms = (Session::Micros() - s->stream_started_us) / 1000;
    // Cleanup performs no allocations and invokes no parent callbacks.
    s->Cleanup();
    Result result = s->r;
    if (s->CanRelease()) delete s;
    // Intentional process-lifetime retention, not a recoverable leak. Parent
    // must not attempt another API/recovery action after process_exit_required.
    return result;
}

inline unsigned SelfTest()
{
    using namespace detail;
    unsigned passed = 0;
    auto check = [&passed](bool ok) {
        if (!ok) throw std::runtime_error("media-self-test");
        ++passed;
    };
    check(!ValidTarget(L"") && !ValidTarget(std::wstring(L"a\0b", 3)));
    check(TargetRole(L"BTHHFENUM", L"MICROSOFT_BLUETOOTH_HFP_HF.INF") &&
        !TargetRole(L"BthHFEnum", L"microsoft_bluetooth_hfp_ag.inf"));
    IntersectionInput request {}; DWORD requestBytes = 0;
    check(!PreparationRequest(2, KSPROPERTY_PIN_MEDIUMS, request, requestBytes) &&
        PreparationRequest(0, KSPROPERTY_PIN_MEDIUMS, request, requestBytes) &&
        PreparationRequest(3, KSPROPERTY_PIN_MEDIUMS, request, requestBytes));
    check(ChildRole(L"BthHFAud", L"microsoft_bluetooth_hfp.inf") &&
        !ChildRole(L"BthHFAud", L"microsoft_bluetooth_hfp_hf.inf"));
    GUID a {1,2,3,{4}}, b {2,2,3,{4}};
    check(SameContainer(a, a) && !SameContainer(a, b) && !SameContainer(a, NullGuid));
    check(!SameIdentity({L"x", a}, {L"X", a}));
    auto chain = [](std::wstring const& node, std::wstring& parent) {
        if (node != L"child") return false;
        parent = L"target"; return true;
    };
    check(ReachesTarget(L"child", L"target", chain) && !ReachesTarget(L"child", L"TARGET", chain));
    check(!ReachesTarget(L"child", L"target",
        [](std::wstring const& n, std::wstring& p) { p = n; return true; }));
    auto resolve = [](std::wstring const& s, DEVINST& n) { n = s == L"other" ? 18 : 17; return true; };
    check(SameFilterNode(L"a", L"b", 17, resolve) && !SameFilterNode(L"a", L"other", 17, resolve) &&
        !SameFilterNode(L"a", L"b", 18, resolve));
    std::vector<Candidate> candidates;
    check(AddUnique(candidates, {L"p",L"a",17}) && AddUnique(candidates, {L"P",L"a",17}) &&
        !AddUnique(candidates, {L"p",L"a",18}));

    KSALLOCATOR_FRAMING_EX ex {};
    ex.CountItems = 1; ex.OutputCompression = {1,1,0};
    ex.FramingItem[0].MemoryType = SystemMemory;
    ex.FramingItem[0].PhysicalRange = {0, (std::numeric_limits<ULONG>::max)(), 1};
    ex.FramingItem[0].FramingRange.Range = {960, 1920, 960};
    ex.FramingItem[0].FileAlignment = 63;
    Framing f;
    auto parse = [&] { return ParseEx(reinterpret_cast<BYTE const*>(&ex), sizeof(ex), f); };
    for (int fail = -1; fail <= 4; ++fail) {
        std::vector<int> seen;
        auto step = [&](int n) { seen.push_back(n); return n != fail; };
        bool ok = StartCapture([&](KSSTATE st){return step(st == KSSTATE_RUN ? 4 : static_cast<int>(st));},
            [&]{return step(3);});
        std::vector<int> expected{0,1,2,3,4};
        if (fail >= 0) expected.resize(static_cast<size_t>(fail+1));
        check(ok == (fail < 0) && seen == expected);
    }
    check(parse() == FramingReason::None && f.bytes == 960 && f.mask == 63);
    check(ParseEx(reinterpret_cast<BYTE const*>(&ex), sizeof(ex) - 1, f) == FramingReason::Malformed);
    ex.CountItems = 2;
    std::vector<BYTE> multiple(offsetof(KSALLOCATOR_FRAMING_EX, FramingItem) + 2 * sizeof(KS_FRAMING_ITEM));
    memcpy(multiple.data(), &ex, sizeof(ex));
    check(ParseEx(multiple.data(), multiple.size(), f) == FramingReason::MultipleProfiles);
    auto saved = ex;
    ex.CountItems = 1;
    ex.FramingItem[0].MemoryType = GUID{STATIC_KSMEMORY_TYPE_KERNEL_NONPAGED};
    ex.FramingItem[0].Flags = KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY | KSALLOCATOR_REQUIREMENTF_PREFERENCES_ONLY;
    ex.FramingItem[0].FramingRange.Range = {160,160,1};
    check(parse() == FramingReason::None && f.bytes == 160);
    ex.FramingItem[0].Flags = KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY;
    check(parse() == FramingReason::Memory);
    ex = saved;
    ex.CountItems = (std::numeric_limits<ULONG>::max)();
    check(parse() == FramingReason::Malformed);
    ex.CountItems = 1;
    ex.FramingItem[0].MemoryType = a;
    check(parse() == FramingReason::Memory);
    ex.FramingItem[0].MemoryType = SystemMemory;
    ex.FramingItem[0].MemoryFlags = KSALLOCATOR_REQUIREMENTF_MUST_ALLOCATE;
    check(parse() == FramingReason::Flags);
    ex.FramingItem[0].MemoryFlags = 0;
    ex.FramingItem[0].Flags = KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY_CUSTOM_ALLOCATION;
    check(parse() == FramingReason::Flags);
    ex.FramingItem[0].Flags = 0;
    ex.FramingItem[0].FileAlignment = 2;
    check(parse() == FramingReason::Alignment);
    ex.FramingItem[0].FileAlignment = 63;
    ex.FramingItem[0].FramingRange.Range = {960, 1920, 0};
    check(parse() == FramingReason::Range);
    ex.FramingItem[0].FramingRange.Range = {961, 961, 1};
    check(parse() == FramingReason::Size);
    ex.FramingItem[0].FramingRange.Range = {960, 960, 1};
    check(parse() == FramingReason::None);
    KSALLOCATOR_FRAMING old {};
    old.RequirementsFlags = KSALLOCATOR_REQUIREMENTF_SYSTEM_MEMORY;
    check(ParseLegacy(reinterpret_cast<BYTE const*>(&old), sizeof(old), f) == FramingReason::None &&
        f.bytes == PreferredFrame);
    old.FrameSize = FrameLimit + 2;
    check(ParseLegacy(reinterpret_cast<BYTE const*>(&old), sizeof(old), f) == FramingReason::Size);
    check(LegacyFallback(ERROR_NOT_SUPPORTED) && !LegacyFallback(ERROR_INVALID_FUNCTION) &&
        !LegacyFallback(ERROR_MORE_DATA) && !LegacyFallback(ERROR_ACCESS_DENIED));
    check(parse() == FramingReason::None);
    Packet packet; packet.Allocate(f); packet.Prepare();
    check(packet.Aligned());
    packet.header.DataUsed = 10;
    check(ReadValid(packet, sizeof(KSSTREAM_HEADER)) && !ReadValid(packet, 10));
    packet.header.OptionsFlags = KSSTREAM_HEADER_OPTIONSF_DATADISCONTINUITY;
    check(!ReadValid(packet, sizeof(KSSTREAM_HEADER)));
    packet.header.OptionsFlags = KSSTREAM_HEADER_OPTIONSF_TIMEDISCONTINUITY;
    check(!ReadValid(packet, sizeof(KSSTREAM_HEADER)));
    packet.header.OptionsFlags = KSSTREAM_HEADER_OPTIONSF_TYPECHANGED;
    check(!ReadValid(packet, sizeof(KSSTREAM_HEADER)));
    packet.header.OptionsFlags = 0;
    packet.header.DataUsed = packet.capacity + 2;
    check(!ReadValid(packet, sizeof(KSSTREAM_HEADER)));
    packet.header.DataUsed = 3;
    check(!ReadValid(packet, sizeof(KSSTREAM_HEADER)));
    int16_t* aligned = packet.data;
    packet.data = reinterpret_cast<int16_t*>(reinterpret_cast<BYTE*>(packet.data) + 1);
    check(!packet.Aligned());
    packet.data = aligned;
    check(Forward[0] == KSSTATE_STOP && Forward[1] == KSSTATE_ACQUIRE &&
        Forward[2] == KSSTATE_PAUSE && Forward[3] == KSSTATE_RUN);
    KSSTATE state = KSSTATE_RUN;
    state = Reverse(state); check(state == KSSTATE_PAUSE);
    state = Reverse(state); check(state == KSSTATE_ACQUIRE);
    state = Reverse(state); check(state == KSSTATE_STOP);
    check(MaySubmit(false, 0, 30000, 960, 0) && !MaySubmit(false, 30000, 30000, 960, 0));
    check(!MaySubmit(true, 0, 30000, 960, 0) && !MaySubmit(false, 29999, 30000, 960, 0));
    check(!MaySubmit(false, 0, 30000, 960, MaxPcmBytes));
    check(MaySubmit(false,31000,60000,160,31000*32,60000*32));
    check(!MaySubmit(false,31000,60000,160,60000*32-158,60000*32));
    check(!MaySubmit(false,60000,60000,160,31000*32,60000*32));
    check(ReadGapValid(2099, 100) && !ReadGapValid(2100, 100) && !ReadGapValid(99, 100));

    Hooks hooks {
        [] { return true; },
        [](int16_t const*, size_t) { return true; }
    };
    {
        std::vector<int16_t> received;
        Hooks receiving = hooks;
        receiving.receive = [&](int16_t const* data, size_t count) {
            received.insert(received.end(), data, data + count); return true;
        };
        auto plan = std::make_unique<Session>(L"synthetic", receiving);
        plan->deadline = GetTickCount64() + MediaMs;
        plan->last_read = GetTickCount64();
        plan->rx.Allocate({6, 3}); plan->rx.Prepare();
        plan->rx.data[0] = 1; plan->rx.data[1] = 2; plan->rx.data[2] = 3;
        plan->rx.header.DataUsed = 6; plan->rx.io.bytes = sizeof(KSSTREAM_HEADER); plan->rx.ready = true;
        check(plan->Receive() && plan->r.received_samples == 3 && plan->r.receive_continuous);
        plan->rx.data[0] = 4;
        plan->rx.header.DataUsed = 2; plan->rx.ready = true;
        check(plan->Receive() && received == std::vector<int16_t>({1,2,3,4}) && plan->r.received_samples == 4);
        plan->rx.header.OptionsFlags = KSSTREAM_HEADER_OPTIONSF_DATADISCONTINUITY; plan->rx.ready = true;
        check(!plan->Receive() && !plan->r.receive_continuous && received.size() == 4);
    }
    check(Run(L"synthetic", {}).get_calls == 0 && Run(L"synthetic", {}).status ==
        std::string("arguments-rejected"));

    struct Fake {
        bool terminal = false;
        DWORD submit = ERROR_IO_PENDING, result = ERROR_OPERATION_ABORTED, cancel = ERROR_NOT_FOUND;
        unsigned polls = 0, cancels = 0, submits = 0;
        DWORD Reset(Io&) { return ERROR_SUCCESS; }
        DWORD Submit(Io&, DWORD, void*, DWORD, void*, DWORD) { ++submits; return submit; }
        DWORD ResultOf(Io& q) { ++polls; q.bytes = 42; return terminal ? result : ERROR_IO_INCOMPLETE; }
        bool Terminal(Io const&) { return terminal; }
        DWORD Cancel(Io&) { ++cancels; return cancel; }
    } fake;
    {
        bool current=true;
        Hooks both=hooks;
        both.authorized=[&]{return current;};
        both.render=[](int16_t* dst,size_t n){std::fill_n(dst,n,int16_t{37});return true;};
        both.output_ready=[]{return true;};
        Session call(L"synthetic",both);
        Fake output;
        call.deadline=GetTickCount64()+MediaMs;call.tx.Allocate({42,3});
        check(call.WritePacket(output,true) && output.submits==1 && call.tx.data[0]==0);
        check(call.WritePacket(output) && output.submits==1 && !call.CanRelease());
        output.terminal=true;output.result=ERROR_SUCCESS;
        check(call.WritePacket(output) && output.submits==2 && call.tx.data[0]==37 &&
            call.r.write_completed==1);
        current=false;
        check(!call.WritePacket(output) && output.submits==2);
        check(Poll(call.tx.io,output) && call.CanRelease());
    }
    auto retained = std::make_unique<Session>(L"synthetic", hooks);
    Io& q = retained->rx.io;
    Result report;
    check(Start(q, fake, nullptr, IOCTL_KS_READ_STREAM, nullptr, 0, nullptr, 0) && q.pending);
    check(!retained->CanRelease());
    Cancel(q, fake, report);
    check(q.pending && report.cancel_not_found == 1 && fake.cancels == 1);
    check(!Poll(q, fake) && q.pending); // Not eligible for destruction/reuse.
    check(!retained->CanRelease());
    check(!Start(q, fake, nullptr, IOCTL_KS_READ_STREAM, nullptr, 0, nullptr, 0) && fake.submits == 1);
    fake.terminal = true;
    check(Poll(q, fake) && !q.pending && q.error == ERROR_OPERATION_ABORTED);
    check(retained->CanRelease());
    fake.terminal = false; fake.cancel = ERROR_SUCCESS;
    check(Start(q, fake, nullptr, IOCTL_KS_READ_STREAM, nullptr, 0, nullptr, 0));
    Cancel(q, fake, report);
    check(q.pending && !Poll(q, fake));
    fake.terminal = true; fake.result = ERROR_SUCCESS;
    check(Poll(q, fake) && !q.pending && q.bytes == 42);
    // Completion can beat cancellation and still be a normal completion.
    fake.submit = ERROR_SUCCESS;
    check(Start(q, fake, nullptr, IOCTL_KS_READ_STREAM, nullptr, 0, nullptr, 0) && !q.pending);
    fake.result = ERROR_GEN_FAILURE;
    check(!Start(q, fake, nullptr, IOCTL_KS_READ_STREAM, nullptr, 0, nullptr, 0) &&
        !q.pending && q.error == ERROR_GEN_FAILURE);
    fake.submit = ERROR_ACCESS_DENIED;
    check(!Start(q, fake, nullptr, IOCTL_KS_READ_STREAM, nullptr, 0, nullptr, 0) &&
        !q.pending && !q.accepted);
    fake.submit = ERROR_IO_PENDING; fake.cancel = ERROR_ACCESS_DENIED; fake.result = ERROR_INVALID_HANDLE;
    check(Start(q, fake, nullptr, IOCTL_KS_READ_STREAM, nullptr, 0, nullptr, 0));
    Cancel(q, fake, report);
    check(report.cancel_error == ERROR_ACCESS_DENIED && !Poll(q, fake) && !retained->CanRelease());
    fake.result = ERROR_SUCCESS;
    check(Poll(q, fake) && retained->CanRelease());
    retained->unknown_handle = true;
    check(!retained->CanRelease());
    retained->unknown_handle = false;
    return passed;
}

} // namespace hf_incoming::media
