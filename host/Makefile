# The game DLL is 32-bit, so the host must be too.
CC      = i686-w64-mingw32-gcc
CFLAGS  = -O2 -Wall -Wextra -Wno-unused-parameter
LDFLAGS = -mwindows -static-libgcc
CLIENT  = ../LegendsOfNorrath Client

LoNHost.exe: lonhost.c tls.c lon_api.h tls.h
	$(CC) $(CFLAGS) -o $@ lonhost.c tls.c $(LDFLAGS) -lgdi32 -luser32 -lws2_32 -lsecur32 -lcrypt32

install: LoNHost.exe
	cp LoNHost.exe "$(CLIENT)/"

run: install
	cd "$(CLIENT)" && wine LoNHost.exe

clean:
	rm -f LoNHost.exe

.PHONY: install run clean
