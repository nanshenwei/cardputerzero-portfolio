"""平台层包入口。

职责：封装 CardputerZero Linux 硬件驱动（framebuffer/evdev/sysfs）与 macOS/Linux 终端模拟后端。
边界：业务与 UI 层只依赖 hardware.py 抽象，禁止直接访问 /dev 或 /sys 路径。
"""
