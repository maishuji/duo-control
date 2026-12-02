/* Explicit opt-in NO-EVENT fixture; global uinput device, removed on FD close. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <unistd.h>

#define NAME "Duo Control Disposable Test Touchscreen (NO EVENTS)"

static volatile sig_atomic_t stop_requested;
static void stop(int signo) { (void)signo; stop_requested = 1; }

static int axis(int fd, unsigned short code) {
    struct uinput_abs_setup abs = {0};
    abs.code = code;
    abs.absinfo.minimum = 0;
    abs.absinfo.maximum = 32767;
    return ioctl(fd, UI_ABS_SETUP, &abs);
}

int main(int argc, char **argv) {
    char *end = NULL;
    long expected_parent;
    int fd;
    struct uinput_setup setup = {0};
    if (argc != 2) return 2;
    errno = 0;
    expected_parent = strtol(argv[1], &end, 10);
    if (errno || end == argv[1] || *end || expected_parent < 2 ||
        expected_parent != (long)getppid()) return 2;
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) != 0 || expected_parent != (long)getppid()) return 3;
    signal(SIGTERM, stop);
    alarm(10);
    fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) { perror("open uinput"); return 4; }
    if (ioctl(fd, UI_SET_EVBIT, EV_KEY) ||
        ioctl(fd, UI_SET_EVBIT, EV_ABS) ||
        ioctl(fd, UI_SET_KEYBIT, BTN_TOUCH) ||
        ioctl(fd, UI_SET_ABSBIT, ABS_X) ||
        ioctl(fd, UI_SET_ABSBIT, ABS_Y) ||
        ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT) ||
        axis(fd, ABS_X) || axis(fd, ABS_Y)) {
        perror("configure uinput"); close(fd); return 5;
    }
    setup.id.bustype = BUS_VIRTUAL;
    setup.id.vendor = 0x1d6b;
    setup.id.product = 0x0dd0;
    setup.id.version = 1;
    memcpy(setup.name, NAME, sizeof(NAME));
    if (ioctl(fd, UI_DEV_SETUP, &setup) || ioctl(fd, UI_DEV_CREATE)) {
        perror("create uinput"); close(fd); return 6;
    }
    puts("READY");
    fflush(stdout);
    while (!stop_requested) pause();
    if (ioctl(fd, UI_DEV_DESTROY)) perror("destroy uinput");
    close(fd);
    return 0;
}
