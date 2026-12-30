/* The interpreter of the tests' fake programs under tests/fast.py: "#!<this program>" instead of "#!/usr/bin/env python3".

   It asks fast.py's warm Python (fast_zygote.py) to run the script, and is the script's process for everybody else: its pid, its
   process group, its command line in ps, its exit code. The warm one runs the same source, in the same folder, with the
   same arguments, environment, stdin, stdout and stderr. Only Python's start-up is saved (about 25 ms each time, 28 times
   in an average test of tests/test_task.py). When this process is killed, the warm one stops the script.

   Anything it cannot carry over exactly (another locale, a PYTHON* setting, a PATH that leads to another python3 or to
   none, no warm Python listening) goes to `env python3` as before, so the worst it does is be slow, and a PATH that
   bin/task broke still breaks its programs.

   Built by fast.py with SOCKET (the warm Pythons' address, without its number), WARM (how many) and PYTHON (what python3 is on PATH). */
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

static void real(char **argv, int argc) {
  char **args = calloc(argc + 2, sizeof *args);
  args[0] = "env", args[1] = "python3";
  for (int i = 1; i < argc; i++) args[i + 1] = argv[i];
  execv("/usr/bin/env", args);
  perror("/usr/bin/env");
  _exit(127);
}

/* Whether PATH leads to the python3 it led to when this was built */
static int same_python(void) {
  const char *path = getenv("PATH");
  while (path && *path) {
    size_t n = strcspn(path, ":");
    char file[4096];
    if (n && n + sizeof "/python3" <= sizeof file) {
      memcpy(file, path, n), strcpy(file + n, "/python3");
      if (!access(file, X_OK)) return strcmp(file, PYTHON) == 0;
    }
    path += n + (path[n] == ':');
  }
  return 0;
}

static int same(const char *name, const char *was) {
  const char *now = getenv(name);
  return strcmp(now ? now : "", was) == 0;
}

static int all(int fd, char *p, size_t n) {
  while (n) {
    ssize_t k = send(fd, p, n, 0);
    if (k < 0 && errno == EINTR) continue;
    if (k <= 0) return -1;
    p += k, n -= k;
  }
  return 0;
}

int main(int argc, char **argv) {
  if (argc < 2 || !same_python() || !same("LANG", WAS_LANG) || !same("LC_ALL", WAS_LC_ALL) || !same("LC_CTYPE", WAS_LC_CTYPE))
    real(argv, argc);
  for (char **e = environ; *e; e++)
    if (!strncmp(*e, "PYTHON", 6)) real(argv, argc);

  char cwd[4096];
  if (!getcwd(cwd, sizeof cwd)) real(argv, argc);
  size_t size = 8 + strlen(cwd) + 1;
  uint32_t count = argc - 1;
  for (int i = 1; i < argc; i++) size += strlen(argv[i]) + 1;
  for (char **e = environ; *e; e++) size += strlen(*e) + 1;
  char *body = malloc(size), *p = body + 8;
  uint32_t length = size - 8;
  memcpy(body, &length, 4), memcpy(body + 4, &count, 4);
  p = stpcpy(p, cwd) + 1;
  for (int i = 1; i < argc; i++) p = stpcpy(p, argv[i]) + 1;
  for (char **e = environ; *e; e++) p = stpcpy(p, *e) + 1;

  int s = socket(AF_UNIX, SOCK_STREAM, 0);
  struct sockaddr_un to = {.sun_family = AF_UNIX};
  snprintf(to.sun_path, sizeof to.sun_path, "%s%d", SOCKET, (int)(getpid() % WARM));
  signal(SIGPIPE, SIG_IGN);
  if (s < 0 || connect(s, (struct sockaddr *)&to, sizeof to)) {
    signal(SIGPIPE, SIG_DFL);
    if (s >= 0) close(s);
    real(argv, argc);
  }
  /* stdin, stdout and stderr go with the first 8 bytes. One of them closed: the real Python copes with that */
  int fds[3] = {0, 1, 2};
  union { struct cmsghdr h; char room[CMSG_SPACE(sizeof fds)]; } c = {0};
  struct iovec io = {body, 8};
  struct msghdr m = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = c.room, .msg_controllen = sizeof c.room};
  c.h.cmsg_level = SOL_SOCKET, c.h.cmsg_type = SCM_RIGHTS, c.h.cmsg_len = CMSG_LEN(sizeof fds);
  memcpy(CMSG_DATA(&c.h), fds, sizeof fds);
  if (sendmsg(s, &m, 0) != 8) {
    signal(SIGPIPE, SIG_DFL);
    close(s);
    real(argv, argc);
  }
  if (all(s, body + 8, size - 8)) _exit(125);
  /* the script holds them now: a reader sees the end when the script closes them, as with a real process */
  close(0), close(1), close(2);
  int32_t code;
  ssize_t k;
  do k = recv(s, &code, sizeof code, MSG_WAITALL);
  while (k < 0 && errno == EINTR);
  if (k != sizeof code) code = -SIGKILL; /* the warm Python is gone: not an exit code of its own making */
  if (code < 0) {
    signal(-code, SIG_DFL);
    kill(getpid(), -code);
  }
  _exit(code & 255);
}
