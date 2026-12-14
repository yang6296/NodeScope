"""Linux disk accounting and the exact shell fragment sent over SSH."""

import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest

from nodescope.disk import DISK_SCRIPT, DiskUsage, disk_usage
from nodescope.monitor import _parse_metrics


GIB = 1024 ** 3


def volume(name, mount, used, size=32):
    return dict(kname=name, type="part", fstype="ext4", mountpoint=mount,
                fssize=size * GIB, fsused=used * GIB if used is not None else None)


def drive(name, size, *children):
    return dict(kname=name, type="disk", size=size * GIB, children=list(children))


def sample(*drives):
    return json.dumps({"blockdevices": drives})


class DiskTests(unittest.TestCase):
    def test_whole_disks_with_separate_data_and_boot_partitions(self):
        # Root occupies only part of the SSD. Partition and whole-disk
        # capacities must not be added together.
        root = volume("nvme0n1p1", "/", 18, 28)
        data = volume("nvme0n1p2", "/data", 80, 180)
        boot = dict(volume("mmcblk0p1", "/boot", 0, 1), fstype="vfat")
        removable = volume("mmcblk0p2", "/media/data set", 4, 25)
        ssd = drive("nvme0n1", 238, root, data)
        ssd["size"] = "256000000000"
        data["fsused"] = str(80 * GIB)
        raw = sample(ssd, drive("mmcblk0", 30, boot, removable))
        self.assertEqual(disk_usage(raw), DiskUsage(256000000000 + 30 * GIB, 102 * GIB, 2))

    def test_lvm_and_duplicate_mounts_are_counted_once(self):
        logical = dict(volume("dm-0", "/data", 40, 90), type="lvm")
        a = drive("sda", 64, logical, dict(logical, mountpoint="/mnt/alias"))
        b = drive("sdb", 64, logical)
        self.assertEqual(disk_usage(sample(a, b, a)), DiskUsage(128 * GIB, 40 * GIB, 2))

    def test_multidevice_btrfs_and_whole_disk_filesystem(self):
        left = dict(volume("sda", "/", 12), type="disk", size=32 * GIB, fstype="btrfs", uuid="shared")
        right = dict(left, kname="sdb", mountpoint="/home")
        self.assertEqual(disk_usage(sample(left, right)), DiskUsage(64 * GIB, 12 * GIB, 2))

    def test_virtual_devices_swap_and_firmware_do_not_inflate_usage(self):
        ignored = [drive(name, 32) for name in ("zram0", "ram1", "loop5", "nbd0", "mmcblk0boot0")]
        ignored.append(dict(drive("sr0", 1), type="rom"))
        disk = drive("mmcblk0", 32, volume("mmcblk0p1", "/", 0),
                     dict(kname="mmcblk0p2", fstype="swap", mountpoint="[SWAP]"))
        self.assertEqual(disk_usage(sample(disk, *ignored)), DiskUsage(32 * GIB, 0, 1))
        self.assertIsNone(disk_usage(sample(*ignored)))

    def test_unknown_usage_is_not_treated_as_empty(self):
        root = volume("sda1", "/", 8)
        backup = volume("sda2", None, None)
        for invalid in (backup, dict(backup, mountpoint="/backup"),
                        dict(backup, mountpoint="/backup", fsused=41 * GIB),
                        dict(backup, mountpoint="/backup", fsused=-1)):
            with self.subTest(node=invalid):
                raw = sample(drive("sda", 64, root, invalid))
                self.assertEqual(disk_usage(raw), DiskUsage(64 * GIB, 8 * GIB, 1, partial=True))
        self.assertIsNone(disk_usage(sample(drive("sda", 64, backup))).used_bytes)
        unknown = drive("sdb", 32, dict(kname="sdb1", type="part"))
        self.assertEqual(disk_usage(sample(drive("sda", 64, root), unknown)),
                         DiskUsage(96 * GIB, 8 * GIB, 2, partial=True))

    def test_bad_payload_does_not_hide_other_resources(self):
        for bad in ("", "not-json", '{"blockdevices":[', sample(None), sample(drive("sda", 0))):
            result = _parse_metrics(f"NS1 kernel=Linux\nNS1 disks={bad}\nNS1 cores=8\n".encode())
            self.assertIsNone(result.disk)
            self.assertEqual(result.cpu_cores, 8)


class DiskCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shell = shutil.which("sh")
        if not cls.shell and (git := shutil.which("git")):
            candidate = Path(git).parent.parent / "bin" / "sh.exe"
            if candidate.is_file():
                cls.shell = str(candidate)
        if not cls.shell:
            raise unittest.SkipTest("A POSIX shell is required to run the telemetry fragment")

    def collect(self, commands):
        script = 'timeout() { shift 3; "$@"; }\n' + commands + "\n" + DISK_SCRIPT
        run = subprocess.run([self.shell, "-c", script], capture_output=True, timeout=8, check=True)
        return _parse_metrics(b"NS1 kernel=Linux\n" + run.stdout).disk

    def test_multiline_json_and_many_partitions_survive_ssh_framing(self):
        partitions = [volume(f"nvme0n1p{n}", f"/vol{n}", 1, 3) for n in range(1, 20)]
        raw = json.dumps({"blockdevices": [drive("nvme0n1", 128, *partitions)]}, indent=2)
        disk = self.collect("lsblk() { printf '%s\\n' " + shlex.quote(raw) + "; }")
        self.assertEqual(disk, DiskUsage(128 * GIB, 19 * GIB, 1))

    def test_legacy_df_matches_only_local_mounts_including_spaces(self):
        old = sample(drive("mmcblk0", 64, dict(kname="mmcblk0p1", mountpoint="/"),
                           dict(kname="mmcblk0p2", mountpoint="/media/training data")))
        commands = 'lsblk() { case "$*" in *FSUSED*) return 1;; esac; printf "%s\\n" ' + shlex.quote(old) + '; }\n'
        disk = self.collect(commands + r'''df() {
            printf '%s\n' 'Filesystem 1024-blocks Used Available Capacity Mounted on' \
                '/dev/root 31457280 12582912 17301504 43% /' \
                '/dev/mmcblk0p2 31457280 1048576 30408704 4% /media/training data' \
                'tmpfs 1000 100 900 10% /run' 'server:/mnt 1000 800 200 80% /network'
        }''')
        self.assertEqual(disk, DiskUsage(64 * GIB, 13 * GIB, 1))

    def test_failed_command_does_not_turn_a_partial_result_into_a_total(self):
        raw = sample(drive("sda", 16, volume("sda1", "/", 4, 10)))
        self.assertIsNone(self.collect("lsblk() { printf '%s\\n' " + shlex.quote(raw) + "; return 1; }"))

    @unittest.skipUnless(sys.platform == "linux", "Requires the Linux block device interface")
    def test_linux_block_inventory(self):
        run = subprocess.run([self.shell, "-c", DISK_SCRIPT], capture_output=True, timeout=10, check=True)
        result = _parse_metrics(b"NS1 kernel=Linux\n" + run.stdout)
        self.assertIsNotNone(result.disk)
        self.assertGreater(result.disk.total_bytes, 0)
        self.assertGreater(result.disk.disk_count, 0)
        source = subprocess.check_output(["findmnt", "-n", "-o", "SOURCE", "/"], text=True).strip()
        if source.startswith("/dev/"):
            self.assertIsNotNone(result.disk.used_bytes)
            self.assertGreater(result.disk.used_bytes, 0)
