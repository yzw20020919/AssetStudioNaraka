# 永劫配套 Blender 插件

本目录收录与 `AssetStudioNaraka` 配套使用的 Blender 插件（建议 Blender 4.3+ / 5.3），所有插件遵循仓库根目录的 [PolyForm Noncommercial License 1.0.0](../LICENSE)（非商业用途）：

| 插件 | 版本 | 目录 / 文件 | 说明 |
| --- | --- | --- | --- |
| 永劫无间模型清单 | 2.0.0 | [Blender/import_naraka_model.py](../Blender/import_naraka_model.py) | 校验单件 JSON 或分件清单，复装并合并同源骨架 |
| 永劫衣装洗练 | 3.3.0 | [永劫衣装洗练/naraka_wardrobe.py](永劫衣装洗练/naraka_wardrobe.py) | RGBA 分区、动态款式、分件、形态与外观方案（[说明](永劫衣装洗练/洗练3.3说明.md)） |
| 永劫动作工坊 (Motion Bridge) | 1.0.0 | [永劫动作工坊/motion_bridge](永劫动作工坊/motion_bridge) | 读取 `Animation/2`，重定向身体与面部轨道并烘焙为 Action/FBX（[说明](永劫动作工坊/使用说明.md)） |
| 珍珠球体工具 · 通用选区 | 2.0.0 | [珍珠球体工具/pearl_sphere_tools](珍珠球体工具/pearl_sphere_tools) | 贴图珠链、独立方片、连片与沿边排珠实体化，保留材质与蒙皮（[说明](珍珠球体工具/通用珍珠_操作说明.txt)） |

可在 GitHub [Releases](../../../releases) 直接下载打包好的 `.zip` 插件包，在 Blender `编辑 → 偏好设置 → 插件 → 从磁盘安装` 选择对应文件即可。
