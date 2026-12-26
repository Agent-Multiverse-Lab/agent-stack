"""容器内每条命令独占一个进程组。仅其监督进程可发信号，不从外部读取 PID。"""

import re
from contextlib import nullcontext

from backend.sandbox.transport import MAX_OUTPUT_BYTES

from .client import DockerClient

# 监督和停止脚本由沙箱服务传入容器。取消标记保留至容器回收，抵挡迟到的 exec/start。
# 启动方先登记 running 再检查 stop，停止方先登记 stop 再检查 running。
_COMMON = r"""
import os, sys, time

prefix = "/tmp/.agent-stack-" + sys.argv[1]
running, stopped = prefix + ".running", prefix + ".stop"

def exists(path):
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False
"""

_SUPERVISE = (
    _COMMON
    + r"""
import select, signal, subprocess

timeout, limit, command = int(sys.argv[2][:-1]), int(sys.argv[3]), sys.argv[4]
output = bytearray()

def collect(stream, delay):
    if select.select([stream], [], [], delay)[0]:
        chunk = os.read(stream.fileno(), 65536)
        if not chunk:
            return False
        # 达到上限后仍排空管道，不让 SIGPIPE 改变命令退出码。
        output.extend(chunk[:limit - len(output)])
    return True

def live(group):
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/" + entry + "/stat", "rb") as stat:
                fields = stat.read().rsplit(b")", 1)[1].split()
            if int(fields[2]) == group and fields[0] not in (b"Z", b"X"):
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False

def terminate(group):
    # 组长尚未 wait 回收，即使 shell 已结束，其 PGID 也不能被另一个命令复用。
    for sig, grace in ((signal.SIGTERM, 0.4), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(group, sig)
        except ProcessLookupError:
            return
        until = time.monotonic() + grace
        while time.monotonic() < until:
            if not live(group):
                return
            time.sleep(0.02)
    if live(group):
        raise RuntimeError("Docker command group is still alive")

def run():
    if exists(stopped):
        return 143
    child = subprocess.Popen(
        ["/bin/bash", "-lc", command],
        start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    status = None
    deadline = time.monotonic() + timeout
    try:
        while not os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            if exists(stopped):
                status = 143
                break
            if time.monotonic() >= deadline:
                status = 124
                break
            if not collect(child.stdout, 0.05):
                time.sleep(0.03)
    finally:
        terminate(child.pid)
    code = child.wait()
    while len(output) < limit and select.select([child.stdout], [], [], 0)[0]:
        if not collect(child.stdout, 0):
            break
    return status if status is not None else (code if code >= 0 else 128 - code)

os.mkdir(running, 0o700)
result = run()
os.rmdir(running)
# 只有进程组确认退出才写出回执。用户输出在监督器内缓冲，不会先于回执发出。
sys.stdout.buffer.write(sys.argv[1].encode("ascii") + output)
sys.exit(result)
"""
)

_STOP = (
    _COMMON
    + r"""
try:
    os.mkdir(stopped, 0o700)
except FileExistsError:
    pass
deadline = time.monotonic() + 3
while exists(running):
    if time.monotonic() >= deadline:
        sys.exit(1)
    time.sleep(0.04)
"""
)


def _args(script: str, command_id: str) -> list[str]:
    if not re.fullmatch("[a-f0-9]{32}", command_id):
        raise ValueError("Invalid Docker command ID")
    return ["python3", "-I", "-c", script, command_id]


def command_args(command_id: str, command: str, timeout: int) -> list[str]:
    """用单独的 argv 传递用户命令，仅保留预算外一个字节判断截断。"""
    if timeout <= 0 or not command.strip():
        raise ValueError("Invalid Docker command")
    return [*_args(_SUPERVISE, command_id), f"{timeout}s", str(MAX_OUTPUT_BYTES + 1), command]


async def stop_command(client: DockerClient, container_id: str, command_id: str) -> None:
    """取消指定实例中的一条命令。确认失败时由调用方保留登记、稍后重试。"""
    result = await client.execute(container_id, _args(_STOP, command_id), 5, guard=nullcontext())
    if result.exit_code != 0:
        raise RuntimeError("Docker command stop was not confirmed")
