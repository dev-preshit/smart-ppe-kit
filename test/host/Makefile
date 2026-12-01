# SC-13: make test   (host unit tests; needs g++, python3, mbedtls headers+lib)
CXX      ?= g++
SRC      := ../../common/src
GEN      := gen/vectors.h
HUB      := ../../firmware/hub/src
CXXFLAGS := -std=c++11 -O1 -g -Wall -Wextra -Wpedantic -Werror -DPPE_HOST_TEST -DPPE_TEST_HOOKS -I$(SRC) -I$(HUB) -I. $(EXTRA_CXXFLAGS)
MBEDLIBS ?= -lmbedcrypto
LIBSRC   := $(SRC)/ppe_proto.cpp $(SRC)/ppe_crypto.cpp $(SRC)/ppe_filter.cpp $(SRC)/ppe_counter.cpp $(SRC)/ppe_log.cpp \
            $(SRC)/ppe_sense.cpp $(SRC)/ppe_settle.cpp $(SRC)/ppe_confirm.cpp $(SRC)/ppe_config.cpp $(SRC)/ppe_rtcctx.cpp $(SRC)/ppe_hooks.cpp $(SRC)/ppe_tx.cpp $(SRC)/ppe_node.cpp $(SRC)/ppe_sleep.cpp
# S3 hub pure logic (no Arduino includes), see firmware/hub/README.md
HUBLIB   := $(HUB)/hub_pipeline.cpp $(HUB)/hub_persist.cpp $(HUB)/hub_scan_supervisor.cpp $(HUB)/hub_hooks.cpp $(HUB)/hub_dump.cpp
TESTSRC  := ppe_test_main.cpp sha256_portable.cpp test_proto.cpp test_filter.cpp test_counter.cpp test_log.cpp \
            test_sense.cpp test_confirm.cpp test_rtcctx.cpp test_hooks.cpp test_hooks_s4.cpp test_tx.cpp test_node.cpp test_sleep.cpp \
            test_hub_pipeline.cpp test_hub_persist.cpp test_hub_scan.cpp test_hub_hooks.cpp test_hub_tc.cpp
# S5 hub logic (own lines so a merge with the S4 node test list stays trivial)
HUBLIB   += $(HUB)/hub_msg.cpp $(HUB)/hub_motor.cpp
TESTSRC  += test_hub_fsm.cpp test_hub_compliance.cpp test_hub_offline.cpp test_hub_msg.cpp test_hub_motor.cpp test_hub_faults.cpp
# S4 node logic added after the S5 merge
LIBSRC   += $(SRC)/ppe_batt.cpp
TESTSRC  += test_batt.cpp
# S6 provisioning (release code)
LIBSRC   += $(SRC)/ppe_prov.cpp
TESTSRC  += test_prov.cpp
# S7 uplink (pure: queue, JSON, backoff, Wi-Fi state machine)
HUBLIB   += $(HUB)/hub_uplink.cpp
TESTSRC  += test_hub_uplink.cpp
BIN      := build/ppe_host_tests

.PHONY: test list clean release_check release_check_node
test: $(BIN) release_check
	./$(BIN)
# The release build (no -DPPE_TEST_HOOKS) must contain no hook code or hook strings (brief story 5, TC-78 idea).
# release_check runs the hub check (S3) and the node check (S2, release_check_node).
release_check: release_check_node $(wildcard $(HUB)/*.cpp) $(wildcard $(HUB)/*.h)
	@mkdir -p build
	$(CXX) -std=c++11 -Wall -Wextra -Werror -I$(SRC) -I$(HUB) -c $(HUB)/hub_hooks.cpp -o build/rel_hooks.o
	$(CXX) -std=c++11 -Wall -Wextra -Werror -I$(SRC) -I$(HUB) -c $(HUB)/hub_dump.cpp -o build/rel_dump.o
	@if strings build/rel_hooks.o build/rel_dump.o | grep -E "rxlog|PPE_HOOK|DUMP|inject|stall|margin|heartbeat|MOTOR|marker|pulse" ; then echo "release_check FAIL: hook strings in the release objects"; exit 1; else echo "release_check PASS: no hook strings in the release objects"; fi
# TC-78: a build without -DPPE_TEST_HOOKS must contain no hook code (node side).
release_check_node:
	@mkdir -p build
	$(CXX) -std=c++11 -Wall -Wextra -Wpedantic -Werror -I$(SRC) -c $(SRC)/ppe_hooks.cpp -o build/ppe_hooks_release.o
	@if nm build/ppe_hooks_release.o | grep -q -E "ppe_hook_parse|ppe_mark_fmt|ppe_cfg_fmt"; then echo "RELEASE CHECK FAILED: hook symbols present"; exit 1; else echo "release_check: no hook symbols"; fi
list: $(BIN)
	./$(BIN) --list
$(GEN): ../../tools/gen_vectors.py
	python3 ../../tools/gen_vectors.py $(GEN)
$(BIN): $(GEN) $(LIBSRC) $(HUBLIB) $(TESTSRC) $(wildcard $(SRC)/*.h) $(wildcard $(HUB)/*.h) $(wildcard *.h)
	@mkdir -p build
	$(CXX) $(CXXFLAGS) $(LIBSRC) $(HUBLIB) $(TESTSRC) $(MBEDLIBS) -o $(BIN)
clean:
	rm -rf build gen
