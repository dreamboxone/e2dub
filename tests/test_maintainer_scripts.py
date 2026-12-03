# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
"""Behaviour of the package install/upgrade scripts.

Installing over a running translation used to leave the previous version in
memory: the DreamOS restart was gated on dreamboxctl existing, nothing checked
whether the GUI actually went away, and workers that ignored SIGTERM survived
holding the tuner.  These tests run the real scripts against fakes.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
SCRIPTS = (
    ("debian", "DreamOS"),
    ("oealliance", "OE-Alliance"),
)


def have_sh():
    return shutil.which("sh") is not None


def read(package, name):
    with open(os.path.join(ROOT, package, name), "r", encoding="utf-8") as fh:
        return fh.read()


@unittest.skipUnless(have_sh(), "POSIX sh is required to run the scripts")
class ScriptSyntaxTests(unittest.TestCase):
    def test_worker_cleanup_ignores_installer_shell_mentioning_plugin_path(self):
        for package, label in SCRIPTS:
            with tempfile.TemporaryDirectory() as directory:
                for pid, executable in (('101', '/bin/sh'), ('102', '/usr/bin/python')):
                    process = os.path.join(directory, pid)
                    os.mkdir(process)
                    os.symlink(executable, os.path.join(process, 'exe'))
                    with open(os.path.join(process, 'cmdline'), 'wb') as handle:
                        handle.write(b'/usr/lib/enigma2/python/Plugins/Extensions/E2Dub/e2dub_audio_helper.py\0')
                source = read(package, 'prerm').split('\ne2dub_signal_workers TERM')[0]
                source = source.replace('/proc/[0-9]*', directory + '/[0-9]*')
                source += '\nkill() { printf "signal %s %s\\n" "$1" "$2"; }\n'
                source += 'e2dub_signal_workers TERM || true\n'
                result = subprocess.run(['sh'], input=source, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), 'signal -TERM 102', label)

    def test_every_maintainer_script_parses(self):
        for package, _label in SCRIPTS:
            for name in ("postinst", "prerm", "postrm"):
                path = os.path.join(ROOT, package, name)
                result = subprocess.run(["sh", "-n", path],
                                        capture_output=True, text=True)
                self.assertEqual(
                    result.returncode, 0,
                    "%s/%s does not parse: %s" % (package, name,
                                                  result.stderr),
                )


class ScriptIntegrityTests(unittest.TestCase):
    """Guard the ways a shell script gets silently corrupted while editing.

    Escape sequences and line continuations are eaten by careless heredoc
    editing; the result still parses, so only a byte-level check catches it.
    A `tr ' ' ' '` instead of `tr '\\000' ' '` would leave NULs in the command
    line and quietly stop matching any worker at all.
    """

    def test_scripts_use_unix_line_endings(self):
        for package, label in SCRIPTS:
            for name in ("postinst", "prerm", "postrm"):
                path = os.path.join(ROOT, package, name)
                with open(path, "rb") as fh:
                    raw = fh.read()
                self.assertNotIn(
                    b"\r\n", raw,
                    "%s/%s has CRLF endings; /bin/sh would refuse it" % (
                        label, name),
                )

    def test_cmdline_is_split_on_nul_not_on_space(self):
        for package, label in SCRIPTS:
            with open(os.path.join(ROOT, package, "prerm"), "rb") as fh:
                raw = fh.read()
            self.assertIn(rb"tr '\000' ' '", raw,
                          "%s: /proc cmdline must be split on NUL" % label)

    def test_case_patterns_kept_their_line_continuations(self):
        for package, label in SCRIPTS:
            with open(os.path.join(ROOT, package, "prerm"), "rb") as fh:
                raw = fh.read()
            self.assertGreaterEqual(
                raw.count(b"|\\\n"), 9,
                "%s: case alternatives lost their continuations" % label,
            )


class RestartPolicyTests(unittest.TestCase):
    """The GUI must be restarted on every image, and it must be verified."""

    def test_restart_is_not_gated_on_one_vendor_tool(self):
        for package, label in SCRIPTS:
            source = read(package, "postinst")
            self.assertIn("e2dub_restart_gui", source, label)
            # dreamboxctl may be tried first but must never be the condition
            # for attempting a restart at all.
            self.assertNotIn(
                "if command -v dreamboxctl >/dev/null 2>&1 && pidof enigma2",
                source, label,
            )

    def test_every_restart_mechanism_is_attempted(self):
        """Each package tries every mechanism its images can actually have.

        The OE-Alliance package deliberately carries no Dreambox tooling, so
        dreamboxctl belongs to the DreamOS package alone.
        """
        common = ("systemctl restart enigma2.service",
                  "/etc/init.d/enigma2 restart", "init 4")
        for package, label in SCRIPTS:
            source = read(package, "postinst")
            for mechanism in common:
                self.assertIn(mechanism, source,
                              "%s: %s missing" % (label, mechanism))
        self.assertIn("dreamboxctl restart", read("debian", "postinst"))
        self.assertNotIn("dreamboxctl", read("oealliance", "postinst"))

    def test_restart_is_verified_and_escalates(self):
        for package, label in SCRIPTS:
            source = read(package, "postinst")
            self.assertIn('CURRENT_PID="$(pidof enigma2', source, label)
            self.assertIn('kill -TERM "$OLD_PID"', source, label)
            self.assertIn('kill -KILL "$OLD_PID"', source, label)

    def test_restart_survives_the_package_manager_exiting(self):
        for package, label in SCRIPTS:
            source = read(package, "postinst")
            self.assertIn("trap '' HUP", source, label)

    def test_the_viewer_is_not_left_waiting_half_a_minute(self):
        """A long silent grace reads as a failed install.

        Traced on a Dreambox One: dreamboxctl restart had no effect at all
        while the plugin was playing, so the whole grace was dead time and
        the SIGTERM after it did the real work.  Worst case must stay well
        under 20 seconds.
        """
        for package, label in SCRIPTS:
            source = read(package, "postinst")
            waits = [int(value) for value in
                     re.findall(r'while \[ "\$WAITED" -lt (\d+) \]', source)]
            self.assertEqual(len(waits), 2,
                             "%s: expected a grace and a post-TERM wait"
                             % label)
            settle = int(re.search(r"sleep (\d+)\n\s+e2dub_restart_gui",
                                   source).group(1))
            worst = settle + waits[0] + waits[1]
            self.assertLessEqual(
                worst, 20,
                "%s: worst-case restart takes %ds; the viewer gives up first"
                % (label, worst),
            )


class WorkerShutdownTests(unittest.TestCase):
    def test_workers_are_killed_not_only_asked_to_stop(self):
        for package, label in SCRIPTS:
            source = read(package, "prerm")
            self.assertIn("e2dub_signal_workers TERM", source, label)
            self.assertIn("e2dub_signal_workers KILL", source, label)

    def test_shutdown_covers_the_spawned_ffmpeg_processes(self):
        for package, label in SCRIPTS:
            source = read(package, "prerm")
            for marker in ("/Plugins/Extensions/E2Dub/", "127.0.0.1:19876",
                           "127.0.0.1:19877", "127.0.0.1:19878", "e2dub.ts"):
                self.assertIn(marker, source, "%s: %s" % (label, marker))


@unittest.skipUnless(have_sh(), "POSIX sh is required to run the scripts")
class RestartFallbackExecutionTests(unittest.TestCase):
    """Run the restart routine with every vendor tool absent."""

    def _run_restart(self, package, provide, hang=None):
        """Return the shell execution trace of the restart routine.

        kill is a shell builtin, so it cannot be intercepted through PATH;
        `sh -x` records what the script actually did, builtins included.
        `hang` installs a tool that never returns, reproducing the receiver's
        dreamboxctl during playback.
        """
        source = read(package, "postinst")
        start = source.index("e2dub_restart_gui() {")
        end = source.index("\n}\n", start) + 3
        routine = source[start:end]

        work = tempfile.mkdtemp()
        try:
            bindir = os.path.join(work, "bin")
            os.makedirs(bindir)
            for tool in list(provide) + ([hang] if hang else []):
                path = os.path.join(bindir, tool)
                with open(path, "w", encoding="utf-8", newline="\n") as fh:
                    if tool == hang:
                        # Block forever without using sleep, which is faked
                        # below: reading a fifo nobody writes to never returns.
                        fifo = os.path.join(work, "block.fifo")
                        fh.write("#!/bin/sh\n"
                                 "[ -p %s ] || mkfifo %s 2>/dev/null\n"
                                 "cat %s\n" % (fifo, fifo, fifo))
                    else:
                        fh.write("#!/bin/sh\nexit 0\n")
                os.chmod(path, 0o755)
            if hang == "systemctl":
                # is-active must succeed so the hanging branch is the one taken.
                path = os.path.join(bindir, "systemctl")
                with open(path, "w", encoding="utf-8", newline="\n") as fh:
                    fifo = os.path.join(work, "block.fifo")
                    fh.write("#!/bin/sh\n"
                             "case \"$*\" in *is-active*) exit 0 ;; esac\n"
                             "[ -p %s ] || mkfifo %s 2>/dev/null\n"
                             "cat %s\n" % (fifo, fifo, fifo))
                os.chmod(path, 0o755)
            # pidof reports the same PID forever, so a restart command that
            # does nothing must still end with the GUI being stopped.
            with open(os.path.join(bindir, "pidof"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\necho 4242\n")
            os.chmod(os.path.join(bindir, "pidof"), 0o755)
            # Keep the test fast: the routine waits up to 35 seconds.
            with open(os.path.join(bindir, "sleep"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(os.path.join(bindir, "sleep"), 0o755)

            script = os.path.join(work, "run.sh")
            with open(script, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(routine + "\ne2dub_restart_gui 4242\n")
            env = dict(os.environ)
            env["PATH"] = bindir + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
            # The trace goes to a file, not a pipe: a backgrounded restart
            # helper that never exits would hold a pipe open forever and the
            # test would hang instead of reporting.
            trace = os.path.join(work, "trace.txt")
            with open(trace, "wb") as sink:
                process = subprocess.Popen(["sh", "-x", script], env=env,
                                           stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL,
                                           stderr=sink)
                try:
                    process.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            with open(trace, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        finally:
            # Release anything still blocked on the fifo before removing it.
            fifo = os.path.join(work, "block.fifo")
            if os.path.exists(fifo):
                try:
                    with open(fifo, "w") as writer:
                        writer.write("\n")
                except OSError:
                    pass
            shutil.rmtree(work, ignore_errors=True)

    def test_dreamboxctl_image_uses_dreamboxctl(self):
        calls = self._run_restart("debian", ["dreamboxctl"])
        self.assertIn("dreamboxctl restart", calls)

    def test_image_without_any_vendor_tool_still_stops_the_gui(self):
        """No dreamboxctl, no systemctl, no init script: must still escalate."""
        calls = self._run_restart("debian", ["init"])
        self.assertIn("init 4", calls)
        self.assertIn("init 3", calls)
        # pidof keeps reporting the old PID, so the routine must not give up.
        self.assertIn("kill -TERM 4242", calls)
        self.assertIn("kill -KILL 4242", calls)

    def test_a_restart_that_does_nothing_is_escalated(self):
        """dreamboxctl exists but is a no-op - the old failure mode."""
        calls = self._run_restart("debian", ["dreamboxctl"])
        self.assertIn("kill -TERM 4242", calls)
        self.assertIn("kill -KILL 4242", calls)

    def test_oealliance_without_systemd_falls_through(self):
        calls = self._run_restart("oealliance", ["init"])
        self.assertIn("init 4", calls)
        self.assertIn("kill -KILL 4242", calls)

    def test_a_restart_helper_that_hangs_does_not_block_the_routine(self):
        """The real failure: dreamboxctl blocks while the plugin is playing.

        Measured on a Dreambox One during translation, dreamboxctl's service
        commands never return.  Waiting for the restart command meant the
        verification loop never ran at all, so nothing restarted and the
        viewer had to do it by hand.
        """
        for package in ("debian", "oealliance"):
            calls = self._run_restart(package, [], hang="dreamboxctl"
                                      if package == "debian" else "systemctl")
            self.assertIn("kill -KILL 4242", calls,
                          "%s: a hanging restart helper stalled the routine"
                          % package)


if __name__ == "__main__":
    unittest.main()
