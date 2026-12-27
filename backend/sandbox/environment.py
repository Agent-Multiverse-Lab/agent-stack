"""在保存和沙箱启动边界共用的命令环境约束。"""

import re

# 不允许重定向解释器、加载器、命令搜索、代理或服务控制配置。
_RESERVED = {
    "_",
    "PATH",
    "HOME",
    "SHELL",
    "USER",
    "LOGNAME",
    "UID",
    "EUID",
    "GROUPS",
    "HOSTNAME",
    "TERM",
    "PWD",
    "OLDPWD",
    "CDPATH",
    "GLOBIGNORE",
    "IFS",
    "ENV",
    "SHELLOPTS",
    "BASHOPTS",
    "PROMPT_COMMAND",
    "PS0",
    "PS1",
    "PS2",
    "PS3",
    "PS4",
    "SHLVL",
    "TMP",
    "TEMP",
    "TMPDIR",
    "LANG",
    "LANGUAGE",
    "TZ",
    "TZDIR",
    "LOCPATH",
    "GCONV_PATH",
    "NLSPATH",
    "GLIBC_TUNABLES",
    "POSIXLY_CORRECT",
    "ZDOTDIR",
    "FPATH",
    "VIRTUAL_ENV",
    "RUBYOPT",
    "RUBYLIB",
    "JAVA_TOOL_OPTIONS",
    "_JAVA_OPTIONS",
    "JDK_JAVA_OPTIONS",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "FTP_PROXY",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "DATABASE_URL",
    "LANGGRAPH_DATABASE_URL",
    "REDIS_URL",
    "MODEL_CREDENTIAL_KEY",
    "ADMIN_EMAILS",
}
_RESERVED_PREFIXES = (
    "LD_",
    "DYLD_",
    "BASH",
    "LC_",
    "XDG_",
    "PYTHON",
    "PERL",
    "NODE_",
    "NPM_CONFIG_",
    "GIT_",
    "SSH_",
    "SSL_",
    "OPENSSL_",
    "SANDBOX_",
    "CUBE_",
    "DOCKER_",
    "ARQ_",
    "JWT_",
    "AGENT_STACK_",
)


def validate_environment(env: dict[str, str]) -> None:
    """保留原值和大小写，限制 exec 环境长度与系统变量覆盖。"""
    if not isinstance(env, dict) or len(env) > 200:
        raise ValueError("最多可设置 200 个环境变量")
    size = 0
    for key, value in env.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", key):
            raise ValueError("变量名仅支持英文字母、数字和下划线，不能以数字开头，最长 128 个字符")
        if key.upper() in _RESERVED or key.upper().startswith(_RESERVED_PREFIXES):
            raise ValueError("不能设置系统保留的环境变量")
        if not isinstance(value, str) or "\0" in value or len(value) > 32768:
            raise ValueError("变量值不得包含空字符，最长 32768 个字符")
        size += len(key) + len(value.encode()) + 2
    if size > 128 * 1024:
        raise ValueError("环境变量总大小不能超过 128 KiB")


def redact_environment(output: str, env: dict[str, str]) -> str:
    """在工具回执进入队列前遮盖直接打印的值，避免短值反复替换掩码。"""
    values = sorted(set(env.values()) - {""}, key=len, reverse=True)
    if not values:
        return output
    # 动态正则的进程级缓存会跨用户保留明文。用环境值禁止的 NUL 隔开已遮盖部分。
    for value in values:
        output = output.replace(value, "\0")
    return output.replace("\0", "••••")
