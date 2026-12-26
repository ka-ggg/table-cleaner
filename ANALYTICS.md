# 访问统计接入（GoatCounter）

当前状态：**已启用**。`docs/index.html` 里 `window.GOATCOUNTER_CODE = "ka-ggg";`，
页面会加载 GoatCounter 的 `count.js`，按路径记录访问量。统计代码是**可插拔**的：
把 `GOATCOUNTER_CODE` 改回空字符串，页面就不加载任何外部脚本，也不产生统计数据。

## 统计覆盖范围（如实口径）

- **只有落地页 `docs/index.html` 加载 GoatCounter**；Streamlit 在线应用（`app.py`）内不加载
  任何统计脚本，`cleaning/`、`.streamlit/` 里也没有统计代码。
- 落地页 → 在线 Demo 的链接带 `utm_source=landing&utm_medium=hero|steps|footer&utm_campaign=table-cleaner`，
  但这些参数只存在于进入 Streamlit 后的 URL 里，**当前没有统计脚本接收，因此这条入口点击
  无法归因**。要统计应用入口需另行接入（会改动应用/配置，须单独批准）；不要把它当成已可观测。
- 落地页卡片/页脚互链带 `utm_source=table-cleaner&utm_medium=landing|footer&utm_campaign=micro-tools`，
  目标是同系列其他微工具的落地页（各自启用 GoatCounter 时可按目标页路径统计访问）；UTM 参数
  供后续分析使用，GoatCounter 默认不把 UTM 拆成归因维度，别把「带了参数」当成「已能归因」。
- 完成/下载后推荐卡带 `utm_source=table-cleaner&utm_medium=done`，目标同样是同系列工具落地页。
- 不要用 `?from=`，GoatCounter 不认这个参数。

## 启用 / 关闭步骤

1. 站点账号代码是 `ka-ggg`（五页共用同一个 GoatCounter 站点，按路径区分，不用建五个站）。
2. 改 `docs/index.html` 里的 `window.GOATCOUNTER_CODE`：填站点代码即启用；空字符串即关闭。
   只填代码，不要把官网给的整段 `<script>` 贴进来。
3. 提交并等 GitHub Pages 上线后，自己打开落地页一次，到 GoatCounter 后台确认该路径出现了访问记录。

## 说明

- GoatCounter 无 cookie、不存个人数据，只记页面访问，不碰用户文件。
- 广告拦截器会挡掉一部分统计（作者估计约三成），数据只作量级参考。
- 隐私文案与实际行为一致：只有落地页加载统计脚本，是否启用由 `GOATCOUNTER_CODE` 决定；
  Streamlit 应用上传的内容不会进入任何统计服务。
