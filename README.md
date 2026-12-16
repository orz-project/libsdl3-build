# libsdl3-build

为 NullPlayer 的 Linux Vulkan 和 Windows D3D12 桌面宿主构建精简 SDL3 共享库。

| 目标          | 构建配置                    | ZIP 内容       |
| ------------- | --------------------------- | -------------- |
| `linux-x64`   | `linux-build-config.json`   | `libSDL3.so.0` |
| `windows-x64` | `windows-build-config.json` | `SDL3.dll`     |

| 文件                    | 作用                                             |
| ----------------------- | ------------------------------------------------ |
| `dependencies.json`     | 锁定 SDL 标签、版本、提交 SHA、提交时间和修订号  |
| `targets.json`          | 安装目录、库名与平台约束                         |
| `*-build-config.json`   | `cmakeOptions`、`cflags`、`ldflags`              |
| `exported-symbols.json` | 导出符号白名单                                   |

## 功能裁剪

两个目标均保留窗口事件、键盘鼠标、剪贴板、文本输入、文件对话框和窗口表面；关闭音频、GPU、摄像头、手柄、触觉、HIDAPI、电源、传感器和托盘，并关闭 `SDL_DYNAMIC_API`、裁剪导出符号以消除死代码。

- **Linux**：保留 Wayland、X11、libdecor、IBus 和 Vulkan 渲染器，相关库运行时动态加载。运行需要 Vulkan loader 与驱动，文件对话框需要桌面 Portal 或 `zenity`。
- **Windows**：保留 Win32 视频驱动、原生 IME、系统对话框和 GDI 窗口表面；关闭 `SDL_RENDER` 与 `SDL_XINPUT`（NullPlayer 通过 HWND 自管 D3D12 交换链），保留 `SDL_DIRECTX` 以读取 DXGI 显示器元数据。

## 构建

要求 Linux x86_64、Python 3 和 Docker。构建在 `ubuntu:26.04` 容器中进行（Linux glibc ≤ 2.43；Windows 使用 Clang/LLD/MinGW-w64 交叉编译）。

```sh
python3 -m libsdl3_build build --target linux-x64      # 默认目标
python3 -m libsdl3_build build --target windows-x64
python3 -m libsdl3_build build --sdl-commit "$SDL_COMMIT"  # SHA、分支或标签
python3 -m libsdl3_build container-image               # 可选：预先准备镜像
python3 -m libsdl3_build update [--write]              # 预览/写入最新 release-3.x.y
```

## 交付物与验证

产物为 `dist/libsdl3-<version>-r<revision>-<target>.zip`（指定提交时为 `-<SHA前12位>`），摘要记录于 `dist/SHA256SUMS`。NullPlayer 通过 `-Pdesktop.libsdl3.localDir=/path/to/libsdl3-build/dist` 读取。

打包与 `verify` 要求导出符号与 `exported-symbols.json` 严格一致，并检查架构、版本和系统依赖；Linux 另执行装载冒烟测试。

```sh
python3 -m libsdl3_build verify --target linux-x64 --path dist/libsdl3-3.4.22-r4-linux-x64.zip
```

## GitHub Actions

每日 UTC 20:30 或手动运行：单元测试后并行构建验证两个目标。

| 手动参数     | 行为                                                                |
| ------------ | ------------------------------------------------------------------- |
| `update`     | 默认关闭；更新正式版快照，有变化时提交推送                          |
| `build`      | `always`（默认）、`never`、`only build after updates`               |
| `publish`    | `always`、`never`（默认）、`only publish after updates`             |
| `sdl_commit` | SHA、分支或标签；留空使用依赖快照                                   |

定时运行等同于开启 `update`、`build=always`、`publish=only publish after updates`。Release 标签与 ZIP 命名一致（`<version>-r<revision>` 或 `<version>-<SHA前12位>`），附两个 ZIP 和 `SHA256SUMS`。

## 测试

```sh
python3 -m unittest discover -s tests -v
```

## 许可证

见 [LICENSE](LICENSE)，SDL 许可证见 [licenses/SDL.txt](licenses/SDL.txt)。
