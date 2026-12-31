KA9Q_WEB_DIR ?= $(HOME)/ka9q-web
FREEDV_BUILD_DIR ?= $(KA9Q_WEB_DIR)/.freedv-build
FREEDV_OUTPUT ?= freedv-receive

.PHONY: freedv
freedv:
	@test -r "$(FREEDV_BUILD_DIR)/built" && \
		test -r "$(FREEDV_BUILD_DIR)/include/rade_api.h" && \
		test -r "$(FREEDV_BUILD_DIR)/include/rade_speech.h" && \
		test -r "$(FREEDV_BUILD_DIR)/librade_internal.a" && \
		test -r "$(FREEDV_BUILD_DIR)/libopus.a" || \
		{ printf 'A completed ka9q-web FreeDV build is required at %s\n' "$(FREEDV_BUILD_DIR)" >&2; exit 1; }
	@set -eu; \
	output=$$(mktemp "$(FREEDV_OUTPUT).XXXXXX"); \
	trap 'rm -f -- "$$output"' EXIT; \
	$(CC) $(CPPFLAGS) $(CFLAGS) -std=c11 -O2 -Wall -Wextra -I"$(FREEDV_BUILD_DIR)/include" \
		-o "$$output" freedv/receive.c freedv/decoder.c $(LDFLAGS) \
		"$(FREEDV_BUILD_DIR)/librade_internal.a" "$(FREEDV_BUILD_DIR)/libopus.a" -lsamplerate -lm; \
	chmod 0755 "$$output"; \
	mv -- "$$output" "$(FREEDV_OUTPUT)"
