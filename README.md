# libsdl3-build

为 Linux 桌面 Vulkan 窗口宿主构建精简 SDL3 共享库，交付目标为 `linux-x64`。

默认源码快照保存在 `dependencies.json`，包含 SDL 正式发行标签、版本、完整提交 SHA、提交时间和打包修订号。构建参数集中在 `build-config.json`，其中 `cmakeOptions` 配置 SDL 和 CMake 开关，`cflags`、`ldflags` 配置编译与链接 flags。

## 保留的能力

支持 Wayland 和 X11 Vulkan 窗口、窗口事件、键盘鼠标、剪贴板、文本输入与文件对话框，保留 Xcursor、XInput2、XRandR、libdecor 和 IME 支持。启用 `SDL_RENDER` 与 `SDL_RENDER_VULKAN`，支持通过 SDL 窗口表面呈现 CPU 图像。

关闭音频、GPU abstraction、摄像头、手柄、触觉、HIDAPI、电源、传感器和托盘子系统。X11、Wayland、Vulkan、libdecor 和 D-Bus 集成在运行时动态加载，需要系统提供对应服务与库。Wayland 窗口表面需要可用的 Vulkan loader 和驱动，文件对话框需要桌面 Portal 服务或 `zenity`。

## 构建

要求 Linux x86_64 宿主、Python 3 和 Docker。构建在 `ubuntu:26.04` 容器中执行，glibc 基线为 2.43。

```sh
python3 -m libsdl3_build build
```

构建自动创建或复用与当前 `Dockerfile` 匹配的本地镜像，拉取源码、编译、验证并打包，使用全部可用 CPU 容量。成功后清理过期构建缓存。也可运行 `python3 -m libsdl3_build container-image` 预先准备镜像。

将 `SDL_COMMIT` 设置为完整的 40 位 SDL 提交 SHA，可临时构建指定提交，版本号从源码读取。

```sh
python3 -m libsdl3_build build --sdl-commit "$SDL_COMMIT"
```

## 更新 SDL 版本

`update` 按数值版本选择最新的 `release-3.x.y` 正式标签，默认预览快照变化。

```sh
python3 -m libsdl3_build update
```

添加 `--write` 将快照写入 `dependencies.json`，后续默认构建使用更新后的版本。

```sh
python3 -m libsdl3_build update --write
```

## GitHub Actions

push、pull request 和手动触发均先运行 Python 单元测试。push 和 pull request 随后构建并验证 `linux-x64`。手动触发可分别控制快照更新、构建与发布，默认不更新快照、每次构建并跳过发布。

| 手动参数 | 行为 |
| --- | --- |
| `update` | 默认关闭，启用后更新快照，有变化时提交并推送到当前分支 |
| `build` | `always`（默认）每次构建，`never` 跳过构建，`only build after updates` 仅在快照有更新时构建 |
| `publish` | `always` 构建成功后发布，`never`（默认）跳过发布，`only publish after updates` 仅在快照有更新且构建成功时发布 |

`sdl_commit` 可填写完整提交 SHA 构建临时版本，留空则使用依赖快照。若临时版本同时满足构建和发布条件，工作流会在提交和推送快照前报错。

构建成功后上传 SDL3 ZIP 和 `SHA256SUMS`，并保存构建与 CMake 配置日志。Release 标签为 `<version>-r<revision>`。发布时校验摘要文件只包含本次 ZIP，已有标签必须指向本次构建的仓库提交。同一 SDL 版本从新提交发布时，先递增 `dependencies.json` 中的 `sdl.revision`。

## 交付物与验证

默认产物为 `dist/libsdl3-<version>-r<revision>-linux-x64.zip`，`revision` 来自依赖快照的 `sdl.revision`。临时提交产物为 `dist/libsdl3-<version>-<SHA前12位>-linux-x64.zip`。`dist/SHA256SUMS` 记录 ZIP 的 SHA-256 摘要。

ZIP 根目录仅包含已解引用并裁剪调试符号的 `libSDL3.so.0`。构建时校验生成的配置头文件、ELF64 x86_64 架构、SONAME、GLIBC 版本上限、系统依赖和必需 API。装载冒烟测试检查初始化、X11 与 Wayland 视频驱动注册、Vulkan renderer 注册和退出。打包时还会核对共享库报告的 SDL 版本与选定源码版本。

将 `SDL_ARTIFACT` 设置为项目目录内的产物路径，可单独验证 ZIP、共享库或安装目录。

```sh
python3 -m libsdl3_build verify --path "$SDL_ARTIFACT"
```

## 测试

```sh
python3 -m unittest discover -s tests -v
```

## 许可证

见 [LICENSE](LICENSE)，SDL 许可证见 [licenses/SDL.txt](licenses/SDL.txt)。
