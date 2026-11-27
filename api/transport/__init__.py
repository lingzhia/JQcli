"""
api.transport - 运输层抽象

将 HTTP 路径和浏览器路径分离，由 TransportDispatcher 统一调度。
"""

from api.transport.base import Transport
from api.transport.http_transport import HttpTransport
from api.transport.browser_transport import BrowserTransport
from api.transport.dispatcher import TransportDispatcher, Mode

__all__ = [
    "Transport",
    "HttpTransport",
    "BrowserTransport",
    "TransportDispatcher",
    "Mode",
]
