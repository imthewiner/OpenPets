# Third-Party Notices / 第三方许可与署名

本仓库的代码与第三方组件、模型分别适用不同许可。使用、修改或再分发前请阅读以下说明及仓库内对应许可文件。

## 1. live2d-py（MIT）

`live2d-py` 的 Python 封装、C++ Wrapper、构建脚本与文档来自 [Arkueid/live2d-py](https://github.com/Arkueid/live2d-py)，适用 MIT License：

```text
MIT License

Copyright (c) 2024 Arkueid

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

仓库根目录 `LICENSE` 为同一 MIT 许可文本；DeskPet / OpenPets 对应用层的增补与修改在 MIT 许可下提供。

## 2. Live2D Cubism Components（非 MIT）

以下目录与文件属于 Live2D Cubism Components，适用 Live2D 各自许可，**不属于 MIT 许可**：

- `Live2D/Core/`：Live2D Cubism Core，适用 **Live2D Proprietary Software License**。可再分发的文件清单见 `Live2D/Core/RedistributableFiles.txt`，条款索引见 `Live2D/Core/LICENSE.md`。
- `Live2D/Framework/`：Live2D Cubism Framework，适用 **Live2D Open Software License**，条款索引见 `Live2D/Framework/LICENSE.md`。
- `Resources/v3/` 下的 Live2D 官方示例模型：适用 **Live2D Free Material License Agreement** 与 **Live2D Cubism 素材样本使用授权要求**，详见 `Resources/v3/README.md`。

Live2D 许可信息与原文以 Live2D 官方网站为准：

- Live2D Open Software License：<https://www.live2d.com/eula/live2d-open-software-license-agreement_cn.html>
- Live2D Proprietary Software License：<https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_cn.html>
- Live2D Free Material License：<https://www.live2d.com/eula/live2d-free-material-license-agreement_cn.html>
- Live2D Cubism 素材样本使用授权要求：<https://www.live2d.com/eula/live2d-sample-model-terms_cn.html>

企业用户如最近会计年度销售额达到或超过 1000 万日元，应按 Live2D 要求确认 Cubism SDK Release License 等商业使用条件。

## 3. Live2D 官方示例模型（Free Material License）

本仓库包含以下 Live2D 原创角色示例模型：

- `Resources/v3/Haru/`（Haru）
- `Resources/v3/Hiyori/`（桃濑日和 / Hiyori Momose）
- `Resources/v3/Mao/`（虹色Mao / Mao Niziiro）
- `Resources/v3/Mark/`（马克君 / Mark-kun）
- `Resources/v3/Rice/`（Rice Glassfield）
- `Resources/v3/Wanko/`（碗中小年糕 / Wankoromochi）

使用上述素材制作作品时，须按 Live2D 条款标注版权声明（中文长/短版本见 `Resources/v3/README.md`），并遵守各角色个别使用条件（例如：Hiyori 不得改动角色设计；Mark 须保持卡通角色特性；Wanko 须尊重“年糕”设定）。这些素材不是开源素材，不得按 MIT 或本项目代码许可再分发。

## 4. 大肥鱼（DeepSeek-chan）模型（作者授权，须署名）

- 目录：`Resources/DeepSeekChan/`
- 模型名称：DeepSeek-chan（大肥鱼）
- 原画及拆分：**神宫凉子**
- Live2D 建模：**霓虹猫_NeonNeko**
- 授权状态：已联系原作者确认，可在声明原作者的前提下开源及公开再分发；使用与再分发须保留上述署名。

该模型的版权归原作者所有，不适用 MIT 许可；详细署名与授权说明见 `Resources/DeepSeekChan/CREDITS.md`。

## 5. 其他说明

- 本仓库未包含未确认授权或不允许再分发的第三方模型（不包含 llny、nn、public_motions、Natori、v2 等模型）。
- 可选集成（rsrs、starmem）为外部程序，本仓库不包含其源码或二进制；使用前请自行确认其各自的许可。
- 通过 `pip` 安装的第三方 Python 包（PyQt5、PyOpenGL、requests、dashscope、edge-tts、pyaudio 等）不随本仓库分发，适用各自许可证。
