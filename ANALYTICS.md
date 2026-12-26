# 访问统计接入（GoatCounter）

当前状态：**已启用**。`docs/index.html` 里 `window.GOATCOUNTER_CODE = "ka-ggg";`，
页面会加载 GoatCounter 的 `count.js`，按路径记录访问量。统计代码是**可插拔**的：
把 `GOATCOUNTER_CODE` 改回空字符串，页面就不加载任何外部脚本，也不产生统计数据。

统计只在落地页 `docs/index.html`；Streamlit 应用内不加载统计脚本（应用入口通过落地页
带 UTM 参数的链接进入，落地页可看到点击来源）。

## 归因口径（已埋好，无需再改链接）

- 落地页 → 在线 Demo：`utm_source=landing&utm_medium=hero|steps|footer&utm_campaign=table-cleaner`
- 落地页卡片/页脚互链：`utm_source=table-cleaner&utm_medium=landing|footer&utm_campaign=micro-tools`
- 完成/下载后推荐卡：`utm_source=table-cleaner&utm_medium=done`
- 不要用 `?from=`，GoatCounter 不认这个参数。

## 启用 / 关闭步骤

1. 站点账号代码是 `ka-ggg`（五页共用同一个 GoatCounter 站点，按路径区分，不用建五个站）。
2. 改 `docs/index.html` 里的 `window.GOATCOUNTER_CODE`：填站点代码即启用；空字符串即关闭。
   只填代码，不要把官网给的整段 `<script>` 贴进来。
3. 提交并等 GitHub Pages 上线后，自己打开页面一次，到 GoatCounter 后台确认该路径出现了访问记录。

## 说明

- GoatCounter 无 cookie、不存个人数据，只记页面访问，不碰用户文件。
- 广告拦截器会挡掉一部分统计（作者估计约三成），数据只作量级参考。
- 隐私文案与实际行为一致：只有落地页加载统计脚本，是否启用由 `GOATCOUNTER_CODE` 决定。
