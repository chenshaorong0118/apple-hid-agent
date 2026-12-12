# StickS3 家庭便利用途 · 独立演示

沿用同一台 Linux 小盒和同一块 M5Stack StickS3（K150）。不需要手机 App、额外电脑、自建远程网关或新硬件。默认运行只展示合成数据与按键状态，**不接触串口、红外、蓝牙、麦克风或网络**，不修改 iHIDCore 固件、HID 或通话进程。下面的 CLI 输出是将来 240×135 小屏可以复用的状态，不表示已经连上小屏或板上按键。

| 场景 | 演示观众能看到什么 | 现实器材和限制 |
| --- | --- | --- |
| 晚安遥控 | 选择已命名的“客厅电视待机”预设，模拟按下确认键，显示“有计划，未发射”；不贴原始码，也不说电视已经关闭 | 真机用自有普通电视和原装遥控，先从有明确待机动作的 NEC 设备开始。若只有电源切换键，不把它当“关机” |
| 房间温湿度卡 | 缩成三行：温度、湿度、传感器电量，断连则显示不可用 | 默认是合成数据；已有兼容的自有 BLE 传感器时才需要下面的只读 BlueZ 模式，不建议为了演示另买 |
| 家庭签到／保养提示 | 屏幕出现“该换滤网了”，按一下标成“按钮已确认”，不打电话、不发消息 | 这是本地便利界面，不证明人平安或任务做完，不是紧急求助或医疗监测；现在模拟的是状态，不提供定时服务 |

从仓库根目录运行（Python 3.11+，标准库）：

~~~bash
python3 examples/sticks3_home/demo.py
python3 examples/sticks3_home/demo.py --scene living-room --confirm-ir
python3 examples/sticks3_home/demo.py --scene check-in --confirm-check-in
python3 -m unittest discover -s examples/sticks3_home -v
~~~

## 可选：只读一个已配对、已连接的房间传感器

指定 Linux 上你已经配对并连接的自有传感器。此模式使用 Linux 的 BlueZ（不是给 StickS3 再开一个 BLE 扫描），要求系统 bus 上已有 BlueZ 和可用的 busctl；不会连接、配对、断开、扫描、订阅或写入，不改现有 HFP 路由。只读取本地配置里的标准特征，路径、服务 UUID、特征 UUID 或协议格式不符就报不可用，不显示旧值。部分传感器只广播或用厂商私有特征，并不兼容。读取时刻不等于传感器的实际采样时刻。

从该已连接设备的本地 BlueZ 对象配置复制实际路径。以下都是占位，不是实际设备；可省略不支持的读数：

~~~json
{
  "device": "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
  "characteristics": {
    "temperature_c": "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/service0001/char0002",
    "humidity_pct": "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/service0001/char0004",
    "battery_pct": "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/service0007/char0008"
  }
}
~~~

本地保存为 room-sensor.json 后运行（请勿提交自家设备地址）：

~~~bash
python3 examples/sticks3_home/demo.py --scene room --bluez-config ./room-sensor.json
~~~

标准特征是 Environmental Sensing 0x181A 下的 Temperature 0x2A6E 和 Humidity 0x2A6F，以及 Battery Service 0x180F 下的 Battery Level 0x2A19。BlueZ 传输用模拟 busctl 输出验证，未连接真传感器；也未验证这台机器的适配器在真实 HFP 通话时并发读取，第一轮真机验收要比较开关传感器读取前后的双向音频、HID 和延时，不默认后台轮询。

## 红外真机单项验证，先不要改主固件

- K150 的 TX 是 GPIO46，RX 是 GPIO42。用 M5 的独立 NEC 教程验证原装遥控：红外需 EXT_5V 供电；接收用 RMT，不用普通 GPIO 解码；关闭板载功放（教程的 M5.Speaker.end()），发射端和接收端从大于 30 cm 开始正对。不要为了红外接收随意把外部 5 V 接到已设为输出的 Grove 或 Hat EXT_5V。
- 不把“能收 NEC”当作能学习所有设备。验证同一个按钮多帧一致、只保存已确认的预设、一次确认只尝试一次。发射回执表示板发了脉冲，不是电器执行状态。实体接管键保持最高优先级，不让模型直接提交原始红外码，不接门锁、电热器或安全负载。
- 接入主库应等待单串口事件分流可用，再单独加板级 IR 能力、明确的维护窗口和硬件验收。收码期间占用板载功放，不同时做板载响铃；Linux HFP 通话仍是独立音频路径，不切到 StickS3。

参考：[M5Stack StickS3 官方硬件](https://docs.m5stack.com/zh_CN/core/StickS3)、[M5 官方 NEC 教程](https://docs.m5stack.com/zh_CN/arduino/m5sticks3/ir_nec)、[BlueZ GattCharacteristic1](https://github.com/bluez/bluez/blob/master/doc/org.bluez.GattCharacteristic.rst)、[Bluetooth SIG Assigned Numbers](https://www.bluetooth.com/specifications/assigned-numbers/) 与 [GATT Specification Supplement](https://www.bluetooth.com/specifications/gss/)。
