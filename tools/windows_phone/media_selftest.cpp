// Desk check only: runs media.hpp's synthetic self-test (fake I/O backends).
// Passing it is not evidence that real HFP audio works.
#include "media.hpp"
#include <cstdio>
#include <exception>

int main() {
    try {
        unsigned passed = hf_incoming::media::SelfTest();
        std::printf("media self-test passed: %u checks\n", passed);
        return 0;
    } catch (std::exception const& error) {
        std::printf("media self-test FAILED: %s\n", error.what());
        return 1;
    }
}
