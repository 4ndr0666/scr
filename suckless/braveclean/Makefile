CC       ?= cc
PREFIX   ?= /usr/local
BINDIR   ?= $(PREFIX)/bin
DESTDIR  ?=
CFLAGS   := -Wall -Wextra -Werror -std=c99 -D_DEFAULT_SOURCE -D_POSIX_C_SOURCE=200809L -D_XOPEN_SOURCE=500 -O3
SANFLAGS := -Wall -Wextra -Werror -std=c99 -D_DEFAULT_SOURCE -D_POSIX_C_SOURCE=200809L -D_XOPEN_SOURCE=500 -fsanitize=address,undefined -g -O1
LDFLAGS  := -lsqlite3
TARGET   := braveclean

.PHONY: all install uninstall asan test test-asan clean

all: $(TARGET)

$(TARGET): braveclean.c
	$(CC) $(CFLAGS) $< -o $@ $(LDFLAGS)

install: $(TARGET)
	install -Dm755 $(TARGET) "$(DESTDIR)$(BINDIR)/$(TARGET)"

uninstall:
	rm -f "$(DESTDIR)$(BINDIR)/$(TARGET)"

$(TARGET)-asan: braveclean.c
	$(CC) $(SANFLAGS) $< -o $@ $(LDFLAGS)

asan: $(TARGET)-asan

test: $(TARGET)
	python3 test_braveclean.py ./$(TARGET)

test-asan: $(TARGET)-asan
	python3 test_braveclean.py ./$(TARGET)-asan

clean:
	rm -f $(TARGET) $(TARGET)-asan
