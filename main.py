from machine import UART
from machine import FPIOA
import time

# ============================================================
# 庐山派 K230 + CanMV IDE
# 通过 UART2 TTL 串口同时控制两个张大头 Emm_V5 闭环步进驱动板
#
# 当前功能:
# 1. 使能地址1电机
# 2. 使能地址2电机
# 3. 给地址1发送“等待同步启动”的位置运动命令
# 4. 给地址2发送“等待同步启动”的位置运动命令
# 5. 发送广播同步启动命令
# 6. 地址1和地址2同时开始转动
# ============================================================


# ============================================================
# 一、协议常量
# ============================================================

# 张大头 Emm_V5 默认校验方式为固定结尾 0x6B
# 每条串口命令最后一个字节都要加 0x6B
CMD_TAIL = 0x6B

# 电机方向定义
# 说明书中:
# 0x00 表示 CW
# 0x01 表示 CCW
CW = 0
CCW = 1


# ============================================================
# 二、电机地址设置
# ============================================================

# 第一个驱动板地址
# 你现在上面的/第一个电机如果是地址1，就保持 1
ADDR_1 = 1

# 第二个驱动板地址
# 你现在下面的/第二个电机如果是地址2，就保持 2
ADDR_2 = 2


# ============================================================
# 三、运动参数设置
# ============================================================

# 两个电机同时转 30 度
#
# 根据 Emm_V5 说明书:
# 在 16 细分下，3200 个脉冲 = 电机转 360 度
#
# 所以:
# 360度 = 3200 脉冲
# 90度  = 800 脉冲
# 30度  = 3200 / 12 = 266.666...
#
# 这里取整数 267 脉冲
MOVE_PULSES = 267

# 运动速度，单位 RPM
# 数值越小转得越慢
# 例如:
# 10  -> 很慢
# 50  -> 慢速
# 300 -> 比较快
SPEED_RPM = 10

# 加速度档位，范围 0~255
# 0 表示不使用曲线加减速，直接按设定速度运行
# 你现在测试用 0 是可以的
ACCEL = 0

# 两个电机的方向设置
#
# 如果某个电机方向反了，只需要改这里:
# DIR_1 = CW  改成 DIR_1 = CCW
# 或
# DIR_2 = CW  改成 DIR_2 = CCW
DIR_1 = CW
DIR_2 = CW


# ============================================================
# 四、庐山派 K230 UART2 引脚说明
# ============================================================

# 使用的是庐山派 K230 侧面 GH1.25 串口座，丝印标号 2
#
# 官方对应关系:
# T -> GPIO11 -> UART2_TXD
# R -> GPIO12 -> UART2_RXD
# G -> GND
# V -> 5V
#
# 接线方式:
# K230 的 T -> 两个驱动板的 RX
# K230 的 G -> 两个驱动板的 GND
# K230 的 R -> 驱动板 TX，可选；多个 TTL TX 不建议直接并联
# K230 的 V -> 不接驱动板 TTL 信号口
#
# 注意:
# 控制电机只需要 K230 TX 发给驱动板 RX，以及共地 GND
# 如果不需要读取驱动板回复，R 可以先不接

fpioa = FPIOA()

# 把 GPIO11 复用成 UART2_TXD
# 也就是侧面 UART2 座子的 T
fpioa.set_function(11, FPIOA.UART2_TXD)

# 把 GPIO12 复用成 UART2_RXD
# 也就是侧面 UART2 座子的 R
fpioa.set_function(12, FPIOA.UART2_RXD)


# ============================================================
# 五、初始化 UART2
# ============================================================

# UART 参数:
# 波特率: 115200
# 数据位: 8
# 校验位: 无
# 停止位: 1
#
# 也就是常说的 115200, 8N1
uart = UART(
    UART.UART2,
    baudrate=115200,
    bits=UART.EIGHTBITS,
    parity=UART.PARITY_NONE,
    stop=UART.STOPBITS_ONE,
)


# ============================================================
# 六、基础工具函数
# ============================================================

def sleep_ms(ms):
    """
    毫秒延时函数。

    CanMV/MicroPython 里一般有 time.sleep_ms()。
    如果某些环境没有，就退回使用 time.sleep()。
    """
    if hasattr(time, "sleep_ms"):
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


def read_reply(timeout_ms=200):
    """
    读取驱动板返回数据。

    注意:
    1. 如果驱动板 Response 设置为 None，驱动板不会回复，返回 None 是正常的。
    2. 如果你没有接 K230 R <- 驱动板 TX，也读不到回复。
    3. 多个驱动板的 TX 不建议直接并联到 K230 R。
    4. 当前控制动作不依赖回复，所以这个函数只是调试用。
    """
    data = b""
    start = time.ticks_ms() if hasattr(time, "ticks_ms") else None
    remain = timeout_ms

    while True:
        chunk = uart.read()
        if chunk:
            data += chunk
            sleep_ms(20)

            # 再读一次，把可能紧跟着到来的剩余字节一起收进来
            more = uart.read()
            if more:
                data += more

            return data

        if start is not None:
            if time.ticks_diff(time.ticks_ms(), start) >= timeout_ms:
                return data if data else None
        else:
            remain -= 10
            if remain <= 0:
                return data if data else None

        sleep_ms(10)


def send_cmd(addr, payload, wait_reply=False):
    """
    发送一帧 Emm_V5 串口命令。

    参数:
    addr:
        电机地址。
        例如 1、2。
        0 是广播地址，常用于同步启动命令。

    payload:
        命令内容，不包含地址和最后的 0x6B。
        例如使能命令 payload 是:
        [0xF3, 0xAB, 0x01, 0x00]

    wait_reply:
        是否等待驱动板回复。
        当前默认 False，因为很多时候驱动器 Response=None 或者没有接 TX 回读。

    最终发送格式:
        地址 + payload + 0x6B
    """
    frame = bytes([addr] + payload + [CMD_TAIL])

    # 通过 UART2 发出去
    uart.write(frame)

    # 在 CanMV 串行终端打印实际发出的字节，方便你核对
    print("send:", [hex(x) for x in frame])

    # 给驱动板一点处理时间
    sleep_ms(50)

    if wait_reply:
        reply = read_reply()
        print("reply:", reply)
        return reply

    return None


# ============================================================
# 七、Emm_V5 电机命令函数
# ============================================================

def enable_motor(addr):
    """
    使能指定地址的电机。

    命令格式:
        地址 + F3 + AB + 使能状态 + 同步标志 + 6B

    当前发送:
        addr F3 AB 01 00 6B

    其中:
        01 表示使能
        00 表示不使用多机同步
    """
    return send_cmd(addr, [0xF3, 0xAB, 0x01, 0x00])


def position_move_sync(addr, direction, speed_rpm, accel, pulses):
    """
    给指定电机发送“位置模式 + 等待同步启动”的命令。

    重要:
    这里最后一个参数 sync = 1。
    所以电机收到这条命令后，不会立刻转动。
    它会先把命令排队，等待后面的同步启动命令:
        00 FF 66 6B

    命令格式:
        地址 + FD + 方向 + 速度 + 加速度 + 脉冲数 + 相对/绝对标志 + 同步标志 + 6B

    当前使用:
        FD          位置模式
        direction   方向，0=CW，1=CCW
        speed_rpm   速度，单位 RPM
        accel       加速度档位
        pulses      脉冲数
        00          相对位置模式
        01          启用同步，等待同步启动
    """
    return send_cmd(addr, [
        0xFD,

        # 方向
        direction & 0xFF,

        # 速度，高字节在前，低字节在后
        (int(speed_rpm) >> 8) & 0xFF,
        int(speed_rpm) & 0xFF,

        # 加速度档位
        int(accel) & 0xFF,

        # 脉冲数，4字节，大端格式
        (int(pulses) >> 24) & 0xFF,
        (int(pulses) >> 16) & 0xFF,
        (int(pulses) >> 8) & 0xFF,
        int(pulses) & 0xFF,

        # 00 表示相对位置模式
        # 01 表示绝对位置模式
        0x00,

        # 01 表示启用多机同步
        # 这条命令发完后电机先不动，等待 sync_start()
        0x01,
    ])


def sync_start():
    """
    广播同步启动命令。

    命令:
        00 FF 66 6B

    含义:
        地址 0 是广播地址。
        所有已经收到 sync=1 运动命令的电机，会在收到这条命令后同时开始运动。
    """
    return send_cmd(0x00, [0xFF, 0x66])


# ============================================================
# 八、主程序
# ============================================================

print("UART2 ready on side socket GPIO11/GPIO12")
print("addr 1 and addr 2 sync move 30 degree")
print("speed rpm =", SPEED_RPM)
sleep_ms(500)


# 1. 使能地址1电机
print("enable motor 1")
enable_motor(ADDR_1)
sleep_ms(300)


# 2. 使能地址2电机
print("enable motor 2")
enable_motor(ADDR_2)
sleep_ms(500)


# 3. 给地址1发送运动命令，但先不启动
print("queue motor 1")
position_move_sync(ADDR_1, DIR_1, SPEED_RPM, ACCEL, MOVE_PULSES)
sleep_ms(100)


# 4. 给地址2发送运动命令，但先不启动
print("queue motor 2")
position_move_sync(ADDR_2, DIR_2, SPEED_RPM, ACCEL, MOVE_PULSES)
sleep_ms(100)


# 5. 广播同步启动，两个电机同时开始运动
print("sync start both motors")
sync_start()


print("done")
