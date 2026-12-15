# BitTorrent 客户端实训

本项目基于 [yet-another-bt 的固定提交](https://github.com/myliang/yet-another-bt/tree/2700155)，提供基础客户端的修复、实时下载与断线续传演示，以及独立的策略对照实验。

[查看优化后的核心源码与测试](optimized/)

[查看基础版完整源码](vendor/basic/) · [查看优化版完整源码](vendor/strategy/)

## 基础客户端

在 Ubuntu 或 WSL Ubuntu 中进入仓库目录，使用 GCC、G++、Make、Git、Python 3.11 或更高版本及 OpenSSL 开发库。

```bash
sudo apt install build-essential git python3 libssl-dev
make -C vendor/basic
make -C vendor/basic test
python3 demo.py --check
python3 demo.py
```

基础版源码已在 `vendor/basic/`，可直接编译和执行关键函数测试。打开 [本机演示](http://127.0.0.1:8765/)，点击「开始下载」。红色表示待完成字节，浅蓝表示分片通过 SHA-1 校验并成功写入。点击「异常暂停」可模拟 Peer 断线，程序复核已下载的分片并保存位图。重新连接后只补尚未完成的片。

![基础版下载进度](docs/live-progress.png)

## 优化后的源码与策略对照

| 源文件 | 对应实现 |
| --- | --- |
| [policy.c](optimized/policy.c) | 位图过滤、稀缺优先贪心、ε-greedy、EWMA、四个常规槽和一个乐观槽，以及按真实余量请求尾块 |
| [session.cpp](optimized/session.cpp) | C++ 下载会话和策略对象的生命周期管理 |
| [test_strategy.c](optimized/tests/test_strategy.c) | 探索概率、上传槽上限、授权方向和撤销补位等测试 |
| [test_client.c](optimized/tests/test_client.c) | 分片、位图、尾块和消息边界测试 |
| [local_download.py](optimized/tests/local_download.py) | 本机 Tracker 与 Peer 的协议回环测试 |

完整优化版在 [`vendor/strategy/`](vendor/strategy/)。在仓库根目录执行以下命令构建和测试。

```bash
make -C vendor/strategy
make -C vendor/strategy test
```

直接打开 `strategy.html` 可查看调度原理演示。如需从固定的上游版本重新应用补丁，可运行 `python3 prepare.py --strategy --vendor /tmp/ttorrent-rebuild`，将还原结果放在独立目录。

- 按位图筛除本地已拥有或对端缺失的分片。优先在未预留的候选中使用稀缺优先贪心及 ε-greedy。
- 使用指数加权移动平均估计速率，以四个常规槽和一个乐观槽分配上传授权，并在事件循环中及时补空槽。
- 按实际余量生成尾块请求，编码成功后再登记待接收请求。
- 使用 C++ 会话类统一调用种子解析、文件和位图初始化及网络循环，并用带自定义删除器的智能指针持有 C 策略对象。

`patches/` 保存基础版和策略版改动，`tools/` 提供实验脚本，`results/` 保存配对实验记录。运行演示会生成独立的小样本。课程种子及其下载内容由课程环境提供。
