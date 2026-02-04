# config-json2 JSON Template Editor (Streamlit)

这是一个基于 **Streamlit** 的 `config-json2` 可视化 JSON 编辑器，用于按阶段（Nodes / Links / Internet / IPv4 / Routing / Mobility / Applications / Simulator）生成符合 schema 的配置文件。

## 运行方式

### 1) 安装依赖
```bash
pip install streamlit jsonschema
```

### 2) 启动
```bash
streamlit run app.py
```

启动后会在浏览器打开编辑页面。

## 使用说明（核心）

1. 左侧是阶段导航（Nodes → Links → ... → Simulator → IO）。
2. 每个阶段都支持 **新增 / 编辑 / 复制 / 删除**（不同阶段按钮略有差异）。
3. 所有输入项：
   - **必填项**：保存/下一步时会校验（弹窗内也支持“保存并关闭”校验）
   - **可选项**：字段名会标注 `（可选）`，不填不会阻止保存

## 常见问题

### Q1：为什么“下一步”提示必填项未填？
- 必填规则来自 schema（并且编辑器会把空字符串当作未填写）。
- 请回到对应阶段补齐必填字段，或在弹窗中点击“保存并关闭”查看具体缺失项。

### Q2：怎么导出 JSON？
进入最后的 **IO** 页面：
- 可以下载单个 `config.json`
- 或下载打包 zip（包含各阶段的 json 文件，用于config-json2模块读取）

---

