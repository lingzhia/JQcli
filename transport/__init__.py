"""
transport 包：HTTP 端点层。

用 httpx 直接请求聚宽平台（joinquant.com），不依赖浏览器。每个模块按业务
领域划分：backtest / strategy / research / community，公共的会话、cookie、
重试与 OAuth 链路在 client.py。本层只关心「怎么把请求发出去、把响应变成
dict」，业务语义在 api/transport/http_transport.py。
"""
