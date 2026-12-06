# libsdl3-build

为 NullPlayer 计划中的 Linux 桌面 Vulkan 窗口宿主构建精简 SDL3 共享库，交付目标为 `linux-x64`。

默认构建使用 `dependencies.json` 记录的 SDL 正式发行标签、版本、完整提交 SHA 和提交时间。SDL 的编译/链接调优参数与 CMake 开关集中在 `build-config.json`。构建成功后自动清理 `build/linux-x64/` 下的过期缓存目录。

`cmakeOptions` 只用于 SDL 和 CMake 开关。编译器与链接器 flags 由独立的 `cflags` 和 `ldflags` 控制，配置校验会拒绝通过 `CMAKE_*_FLAGS` 绕过这些值。

## 保留的能力

Linux 播放宿主计划使用 SDL3 创建 Wayland 或 X11 Vulkan 窗口，并通过 SDL 处理窗口事件、键盘鼠标、剪贴板和文本输入。构建保留 `SDL_VIDEO`、Vulkan window surface、Wayland、X11、Xcursor、XInput2、XRandR、Wayland libdecor，以及 X11/IBus 和 Wayland 文本输入所需的 IME 支持。

SDL3 的音频输出、GPU abstraction、SDL renderer、摄像头、手柄、触觉、HIDAPI、电源、传感器、通用对话框和 tray subsystem 均关闭。播放器音视频由 libmpv/Skiko 路径承担，StatusNotifier 托盘由 NullPlayer 自己集成。SDL 的 X11、Wayland、Vulkan、libdecor 和 D-Bus 集成在运行时动态加载。

SDL tray 关闭后，上游仍会编译 tray 的 dummy 实现。Wayland、X11、Vulkan、IME 的运行能力需要运行系统提供对应的窗口栈、Vulkan loader 和输入法服务。

## 构建

要求 Linux x86_64 宿主和 Docker。构建目标固定为 Linux x64，实际构建在 `ubuntu:26.04` 容器中执行，保持 glibc 2.43 基线。

```sh
python3 -m libsdl3_build build
```

构建会查找并复用与当前 `Dockerfile` 内容匹配的本地镜像（通过镜像 label 记录输入 SHA-256 摘要）；缺少匹配镜像时自动构建，并按分钟时间戳命名为 `libsdl3-build:local-YYYYMMDDHHMM`（复用时保留原标签，不创建新标签），然后拉取 `dependencies.json` 中的 SDL 提交、配置 CMake、构建共享库并运行验证。构建自动使用全部可用 CPU 核心进行并行编译。

```sh
python3 -m libsdl3_build container-image
python3 -m libsdl3_build build
```

指定 `--sdl-commit` 可以临时构建一个完整的 40 位 SDL 提交 SHA。版本号从该提交的 `include/SDL3/SDL_version.h` 读取。该参数只对本次构建生效。

```sh
python3 -m libsdl3_build build --sdl-commit "$SDL_COMMIT"
```

运行前将 `SDL_COMMIT` 设置为要构建的完整提交 SHA。

## 更新 SDL 版本

`update` 查询上游正式的 `release-3.x.y` 标签，按数值版本选择最新版本，默认预览标签、版本、提交 SHA 和提交时间的变化。使用 `--write` 将快照写入 `dependencies.json`，后续默认构建读取更新后的快照。

```sh
python3 -m libsdl3_build update --write
python3 -m libsdl3_build build
```

只查看最新快照和差异时运行默认命令。

```sh
python3 -m libsdl3_build update
```

## GitHub Actions

工作流在 push、pull request 和手动触发时运行，所有模式都先在 Ubuntu 26.04 runner 执行 Python 单元测试。push 和 pull request 随后使用 Docker 内的 Ubuntu 26.04 构建并验证 `linux-x64`。

手动触发提供两个下拉列表，默认选择 `build only` 与 `never publish`。

| `mode` | 行为 |
| --- | --- |
| `build only` | 使用当前依赖快照构建并验证 `linux-x64` |
| `update only` | 查询最新 SDL 正式版本，更新 `dependencies.json`，有变化时提交并推送到当前分支 |
| `update&build` | 先更新依赖快照，再基于更新后的仓库提交构建并验证 `linux-x64` |

| `publish` | 行为 |
| --- | --- |
| `Always publish` | 构建成功后发布或更新 GitHub Release |
| `never publish` | 跳过 GitHub Release 发布 |
| `only publish after updates` | 本次运行实际更新了依赖快照且构建成功时发布或更新 GitHub Release |

`update only` 只执行更新，任意发布策略都跳过 Release。手动触发时还可在 `sdl_commit` 输入框填写 SDL 提交 SHA，通过 `--sdl-commit` 构建该提交。留空则使用 `dependencies.json` 中的快照。`sdl_commit` 非空且发布条件满足时，准备任务会在提交和推送依赖快照前拒绝发布临时提交。缓存键包含指定的提交 SHA 或 `pinned` 标记，以及依赖快照和构建输入的摘要。

构建成功后会在 Actions 运行记录中上传 SDL3 ZIP 和 `SHA256SUMS`，并保存构建日志与 CMake 配置日志。满足发布条件时，同步上传 `libsdl3-<version>-r<revision>-linux-x64.zip` 与 `SHA256SUMS` 到对应的 `<version>-r<revision>` GitHub Release。

## 交付物

默认构建生成 `dist/libsdl3-<version>-r<revision>-linux-x64.zip`（例如 `libsdl3-3.4.22-r1-linux-x64.zip`，`<revision>` 来自 `dependencies.json` 的 `sdl.revision`）。指定 `--sdl-commit` 时生成 `dist/libsdl3-<version>-<SHA前12位>-linux-x64.zip`，以提交标识同版本源码的不同构建。`dist/SHA256SUMS` 记录 ZIP 的 SHA-256 摘要。

ZIP 为纯运行时扁平归档，根目录仅包含单个真实 ELF 文件 `libSDL3.so.0`（已解引用并裁剪调试符号）。`build` 阶段在打包前仍会校验生成配置头文件 `SDL_build_config.h` 中的裁剪与动态加载宏开关。

ZIP 与 `SHA256SUMS` 在分发锁内发布，发布失败时恢复上一次成功的产物和摘要。正式版本与临时提交的 ZIP 可以共存。构建完成后的缓存清理仅删除过期的 16 位十六进制 identity 常规目录。验证 ZIP 时，验证器负责清理自己创建的临时解压目录。可单独验证已生成的产物。

```sh
python3 -m libsdl3_build verify --path "$SDL_ARTIFACT"
```

运行前将 `SDL_ARTIFACT` 设置为产物路径。

自动验证 ZIP 仅包含常规文件 `libSDL3.so.0`、ELF64 x86_64 类型、`libSDL3.so.0` SONAME、GLIBC 版本上限、系统动态依赖白名单、必需 SDL 窗口/Vulkan/事件 API，以及 `SDL_Init(0)`/版本读取/退出的装载冒烟测试。

## 目录

| 路径 | 内容 |
| --- | --- |
| `libsdl3_build/` | 标准库 CLI、上游快照、构建、打包和 ELF 验证 |
| `build-config.json` | SDL 子系统、Linux 后端、优化参数和安装选项 |
| `dependencies.json` | SDL release tag、版本、提交和提交时间 |
| `targets.json` | 唯一的 `linux-x64` 目标 |
| `tests/` | 纯 Python 单元测试 |
| `.github/workflows/build.yml` | Linux x64 的测试、Docker 构建与产物上传 |
| `Dockerfile` | Ubuntu 26.04 构建环境 |
| `licenses/SDL.txt` | SDL 上游许可证 |

运行单元测试：

```sh
python3 -m unittest discover -s tests -v
```

## 许可证

见 [LICENSE](LICENSE)，第三方组件许可证见 `licenses/`。
