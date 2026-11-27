"""socket 的公共小工具。

关闭 socket 在客户端与服务端两侧都要做，且两侧都必须「关不掉也不许
抛异常」——收尾路径上再抛异常只会盖住真正的原因。
"""

from __future__ import annotations

import logging
import socket

logger = logging.getLogger(__name__)


def close_socket_quietly(sock: socket.socket | None) -> None:
    """关掉 socket，吞掉关闭时的 OSError。None 是合法的空操作。"""
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        logger.debug("关闭 socket 失败", exc_info=True)
