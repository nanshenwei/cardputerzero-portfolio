"""局域网 Web 管理后台包入口。

职责：汇总轻量 HTTP API 服务与移动端自适应单页管理界面。
边界：仅负责请求解析、PIN 校验与 DTO 序列化，业务逻辑全部委托 PortfolioService。
"""
