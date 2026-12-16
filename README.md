# 徵羽经辞录·天康

[游戏与设定说明](map-site/README.md) · [地图原图](地图.png) · [地点插画](images) · [Agent 运行时](agent-runtime/README.md) · [浏览器扩展](image-browser/README.md)

## 本地浏览

在项目根目录执行以下命令，使用 Python 3.10 或更高版本。

```sh
cd map-site
python server.py --port 8787
```

打开 [本地网站](http://127.0.0.1:8787/)，注册本地账号后进入设定集和角色系统。

## 游戏运行

使用 Node.js 24 或更高版本，在 `agent-runtime` 下运行 `npm ci`，按运行时说明配置模型密钥。停止上面的浏览服务后，在 `map-site` 下运行 `npm start`。默认每日模型预算为 200 元，实际调用会产生费用。

使用生图扩展前，将项目中的 `00000000-0000-4000-8000-000000000000` 替换为自己的 ChatGPT 对话 ID。
