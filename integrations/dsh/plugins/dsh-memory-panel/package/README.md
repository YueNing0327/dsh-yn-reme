# @local/dsh-memory-panel

Steno 安装包内的只读记忆侧栏。通过 `remePanel/spaces` 读取当前空间列表和显示名，不依赖单独的路由脚本。用户切换空间、点击「重新读取」或窗口重新获得焦点时，侧栏会读取所选空间或刷新空间列表。多空间首次使用需选择空间；已选空间失效时不会自行打开另一空间。

## 只读接口

- `remePanel/spaces` 不传参数。其余方法均要求 `args.input.space` 为已有的空间 ID。
- `list`、`load`（相对文本路径 `path`）、`search`（`query`）、`diagnostics` 仅转发到所选本机回环端点，使用该空间的凭据。只允许五项后端作业：`list`、`load`、`search`、`health_check`、`status`。
- `hot` 先检查当前空间后端，再只读该空间的 `persona.json`、`rules.json` 和可选的 `public.json`、`release.json`；兼容旧 `pools/` 布局。切换时清除旧缓存并丢弃迟到的响应。
- 面板不接收写入请求，不触发自动记忆或梦境，不注册智能体工具，不把密钥交给浏览器。

## 旧版独立安装

只有独立安装、不使用统一空间注册表时才需要旧路由。配置的 `routerFile` 和 `hotDir` 优先于环境变量 `STENO_ROUTER_FILE`、`STENO_HOT_DIR`，最后才读取约定目录下的路由和热层。支持 `loader/volatile-update`。路由文件仅使用可信本地代码；每项应提供 `id`、`root`、`endpoint`（`http://127.0.0.1:<端口>`）、`tokenFile`，可选 `name` 和 `hotDir`。缺少配置返回错误，不创建文件。不要与 Steno 统一包重复挂载同一网关。
