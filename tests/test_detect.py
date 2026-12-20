from ramusb.detect import (
    Pool,
    cgroup_memory_limits,
    detect_ram,
    detect_vram,
    find_pool,
    parse_meminfo,
    parse_nvidia_smi,
    parse_rocm_smi,
)

MEMINFO = """MemTotal:        8000000 kB
MemFree:         1000000 kB
MemAvailable:    6000000 kB
Buffers:          100000 kB
Cached:          1000000 kB
SwapTotal:             0 kB
"""

NVIDIA = """0, NVIDIA GeForce RTX 3060, 12288, 11000
1, NVIDIA RTX A4000, 16376, 16000
"""

ROCM = """
{
  "card0": {
    "Card series": "Radeon RX 6900 XT",
    "VRAM Total Memory (B)": "17163091968",
    "VRAM Total Used Memory (B)": "163091968"
  },
  "card1": {
    "VRAM Total Memory (B)": "8589934592",
    "VRAM Total Used Memory (B)": "0"
  }
}
"""


def test_parse_meminfo():
    info = parse_meminfo(MEMINFO)
    assert info["MemTotal"] == 8_000_000 * 1024
    assert info["MemAvailable"] == 6_000_000 * 1024


def test_detect_ram_with_file_and_no_cgroup(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(MEMINFO)
    cgroup_root = tmp_path / "cgroup"
    cgroup_root.mkdir()
    proc_cgroup = tmp_path / "cgroup_self"
    proc_cgroup.write_text("")
    pool = detect_ram(str(meminfo), str(cgroup_root), str(proc_cgroup))
    assert pool is not None
    assert pool.kind == "ram"
    assert pool.total == 8_000_000 * 1024
    assert pool.available == 6_000_000 * 1024


def test_detect_ram_cgroup_limit(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(MEMINFO)
    root = tmp_path / "cgroup"
    directory = root / "container"
    directory.mkdir(parents=True)
    (directory / "memory.max").write_text(str(2 * 1024**3))
    (directory / "memory.current").write_text(str(512 * 1024**2))
    proc_cgroup = tmp_path / "cgroup_self"
    proc_cgroup.write_text("0::/container\n")
    pool = detect_ram(str(meminfo), str(root), str(proc_cgroup))
    assert pool is not None
    assert pool.total == 2 * 1024**3
    assert pool.available == 1024**3 + 512 * 1024**2


def test_cgroup_v2_unlimited(tmp_path):
    root = tmp_path / "cgroup"
    root.mkdir()
    (root / "memory.max").write_text("max")
    (root / "memory.current").write_text("100")
    assert cgroup_memory_limits(str(root), "0::/\n") == (None, 100)


def test_cgroup_v1(tmp_path):
    root = tmp_path / "cgroup"
    directory = root / "memory" / "docker" / "abc"
    directory.mkdir(parents=True)
    (directory / "memory.limit_in_bytes").write_text(str(1024**3))
    (directory / "memory.usage_in_bytes").write_text(str(1024**2))
    limit, usage = cgroup_memory_limits(str(root), "5:memory:/docker/abc\n")
    assert limit == 1024**3
    assert usage == 1024**2


def test_parse_nvidia_smi():
    devices = parse_nvidia_smi(NVIDIA)
    assert len(devices) == 2
    assert devices[0]["index"] == 0
    assert devices[0]["name"] == "NVIDIA GeForce RTX 3060"
    assert devices[0]["total"] == 12288 * 1024**2
    assert devices[0]["available"] == 11000 * 1024**2


def test_parse_rocm_smi():
    devices = parse_rocm_smi(ROCM)
    assert len(devices) == 2
    assert devices[0]["index"] == 0
    assert devices[0]["total"] == 17163091968
    assert devices[0]["available"] == 17163091968 - 163091968
    assert devices[1]["available"] == 8589934592


def test_parse_rocm_invalid():
    assert parse_rocm_smi("not json") == []


def test_detect_vram_with_runner():
    def runner(command, timeout):
        assert command[0] == "nvidia-smi"
        return NVIDIA

    pools = detect_vram(runner)
    assert len(pools) == 2
    assert pools[0].kind == "vram"
    assert pools[0].source == "nvidia-smi"
    assert pools[0].available == 11000 * 1024**2


def test_detect_vram_no_gpu():
    def runner(command, timeout):
        return None

    assert detect_vram(runner) == []


def test_find_pool():
    pools = [
        Pool("ram", 0, "RAM", 100, 90, "test"),
        Pool("vram", 0, "GPU0", 100, 90, "test"),
        Pool("vram", 1, "GPU1", 100, 90, "test"),
    ]
    assert find_pool(pools, "vram", 1).name == "GPU1"
    assert find_pool(pools, "ram", 5).name == "RAM"
