# 橘座设计资料

本目录仅提交 Markdown 文档。下方的相对链接指向本地设计文件，单独克隆仓库不会下载这些素材。

| 当前版本 | 文件 |
| --- | --- |
| 移动端交互原型 | [行程模拟](prototypes/juzuo-motion.html) · [二维动画预览](animations/juzuo-motion.mp4) |
| 角色形象 | [正脸渲染](character/juzuo-portrait.png) · [表情原图](character/juzuo-expressions.png) · [步态原图](character/juzuo-walk.png) |
| 三维动画 | [全身慢走](animations/juzuo-round.mp4) · [表情特写](animations/juzuo-glance.mp4) |
| Blender 工程 | [圆脸版双机位工程](blender/juzuo-round.blend) · [建模脚本及基础模型](blender/source/) |

HTML 原型保留了当时的二维角色和模拟行程数据。新版三维橘座可在视频和 Blender 工程里查看。打开工程后，在场景菜单切换全身和特写，第 179 帧可以查看侧眼的表情。

## 设计过程

- [界面风格](prototypes/metro-preview.html) · [通勤场景](prototypes/ride-break.html) · [配色稿](prototypes/styles.png) · [车窗背景](prototypes/train-window.png)
- [橘猫动作探索](prototypes/orange-cat-studio.html) · [三种形象对比](prototypes/ginger-tabbies.html) · [其他候选形象](character/concepts/)
- [大福上车](prototypes/dafu-on-board.html) · [更名为橘座](prototypes/ju-zuo.html) · [慢步试验](prototypes/juzuo-stroll.html)
- [首版三维工程](blender/juzuo-blender.blend) · [首版动画](animations/juzuo-blender.mp4) · [圆脸试渲染](character/juzuo-round-study.png)

## 重新生成圆脸版工程

直接编辑已有的 `.blend` 文件无需运行脚本。要从基础模型重建，先把 [source](blender/source/) 的内容复制到空目录，在副本中运行以下命令。验证环境为 Python 3.11、bpy 4.5.18 和 NumPy 1.26.4。

```sh
python3 prepare.py
python3 meshdata.py
FUZZ=1 python3 -c 'import movie'
python3 package.py
```

输出为 `package/juzuo-round.blend`。脚本会在工作目录生成中间文件，以上命令仅重建工程。

## 素材来源

[原始参考图](character/reference.png) 由用户提供，用于角色造型参考。

[基础模型](blender/source/stripe.glb) 为 DreamNoms 创作的 [Stripe the Cat Rigged and Animated](https://sketchfab.com/3d-models/stripe-the-cat-rigged-and-animated-2e3030b71a6d4b219fdc7304f8e58013)，使用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 许可。橘座沿用了身体网格和步行动作，调整了体型、步态和脚掌落点，重做了头部、尾巴、表情、毛发及车厢场景。
