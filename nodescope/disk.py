"""Summarize Linux local disks and their mounted filesystems."""

from dataclasses import dataclass
import json
import re


# Avoid probing network mounts. Older util-linux releases need df for usage.
# Keep the optional data within the SSH sample budget even on container hosts.
DISK_SCRIPT = r'''
disk_query() {
    if command -v timeout >/dev/null; then
        timeout -k 1 2 "$@"
    else
        "$@"
    fi
}
disk_columns=NAME,KNAME,TYPE,SIZE,FSTYPE,UUID,MOUNTPOINT
if disks=$(disk_query lsblk -b -J -e 1,7 -o "$disk_columns,FSSIZE,FSUSED" 2>/dev/null); then
    :
elif disks=$(disk_query lsblk -b -J -e 1,7 -o "$disk_columns" 2>/dev/null); then
    disk_query df -kPl 2>/dev/null | awk '/^\/dev\// && NF >= 6 {print "NS1 df=" $0}' | head -c 8192
    printf '\n'
else
    disks=
fi
if [ -n "$disks" ]; then
    printf 'NS1 disks='
    printf '%s' "$disks" | tr -d '\n' | head -c 32768
    printf '\n'
fi
'''


@dataclass(frozen=True)
class DiskUsage:
    total_bytes: int
    used_bytes: int | None
    disk_count: int
    partial: bool = False


def _bytes(value):
    # util-linux versions differ on whether --bytes JSON values are strings.
    if isinstance(value, (str, int)) and re.fullmatch(r'[0-9]{1,20}', str(value)):
        return int(value)
    return None


def _legacy_usage(lines):
    result = {}
    for line in lines:
        fields = line.split(None, 5)
        if len(fields) != 6 or not fields[0].startswith('/dev/'):
            continue
        total, used = _bytes(fields[1]), _bytes(fields[2])
        if total and used is not None and used <= total:
            result[fields[5]] = used * 1024
    return result


def _local_disk(node):
    # zram often appears as TYPE=disk on Jetson. eMMC boot areas are
    # separate firmware devices, not additional user-addressable disks.
    name = node.get('kname', '')
    return node.get('type') == 'disk' and not re.fullmatch(
        r'(?:z?ram|loop|nbd|rbd|zd|fd)\d+|mmcblk\d+(?:boot\d+|rpmb)', name)


def disk_usage(raw: str, df_lines=()) -> DiskUsage | None:
    """Count each physical disk and each readable filesystem only once."""
    if not raw:
        return None
    try:
        roots = json.loads(raw)['blockdevices']
        if not isinstance(roots, list):
            return None
        return _summarize(roots, _legacy_usage(df_lines))
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        # Invalid or truncated disk output must not hide CPU/GPU samples.
        return None


def _summarize(roots, legacy):
    disks = {}
    usage = {}
    missing = set()
    for root in roots:
        if not _local_disk(root):
            continue
        size = _bytes(root.get('size'))
        if not size or not root.get('kname'):
            return None
        disks[root['kname']] = size
        has_volume = False
        pending = [root]
        while pending:
            node = pending.pop()
            children = node.get('children') or []
            pending.extend(children)
            mount = node.get('mountpoint')
            fstype = node.get('fstype')
            if fstype == 'swap' or mount == '[SWAP]':
                has_volume = True
                continue
            # Shared LVM and RAID volumes can appear under several parents.
            # A multi-device Btrfs filesystem also spans distinct kernel names.
            key = node['kname']
            if fstype == 'btrfs' and node.get('uuid'):
                key = ('btrfs', node['uuid'])
            if not mount:
                if not children and (fstype or node is root):
                    missing.add(key)
                continue
            has_volume = True
            if 'fsused' in node:
                total = _bytes(node.get('fssize'))
                used = _bytes(node['fsused'])
                if not total or used is None or used > total:
                    missing.add(key)
                    continue
            else:
                used = legacy.get(mount)
                if used is None:
                    missing.add(key)
                    continue
            usage[key] = used
        if not has_volume:
            # A second disk with unrecognised partitions cannot be assumed empty.
            missing.add(root['kname'])

    if not disks:
        return None
    capacity = sum(disks.values())
    used = sum(usage.values()) if usage else None
    if used is not None and used > capacity:
        used = None
    return DiskUsage(capacity, used, len(disks), bool(missing - usage.keys()))
