# DrawrtAI

项目名：DrawrtAI - 艺绘（v0.1.0）

文档版本：v1.0

创建时间：2026-11-30

截止时间：2026-12-24

开发者：phosicX, q-u123, 1OvO1666, zhaonaozi



## 背景与目标

- 项目背景：个人喜好 + 课程期末大作业
- 项目目标：使用Agent（dsh）搭建一个免费AI绘画平台
- 本期做：文生图，下载图片，任务队列
- 本期不做：用户注册/登录，图片详情，收藏，历史记录，图像编辑，超分，不公网开放


## 功能详情
1. 文生图：
  - 模式：普通/高级；
  - 结果：返回生成图片的略缩图；
  - 异常：传入/传出不合规内容直接拦截并向用户弹出警告，拦截下载；
---

2. 下载图片：
 - 入口：文生图；
 - 结果：下载原始png图片；
---

3. 任务队列：
 - 方式：根据先后顺序排队，同一时刻只进行同一批次图像生成；
 - 显示：向用户显示排队人数；
---


## 核心流程
1. 普通绘画流程
 - 用户选择普通模式，选择模型、输入想生成内容、选择分辨率、数量，是否超分。传LLM模型（API）检验图片是否不合规随后分析要求，生成正面、负面提示词，传本机ComfyUI（API），接收图片， 传LLM模型检验图片是否不合规，传前端。
---

2. 高级绘画流程
 - 用户选择高级模式，选择模型、输入正面提示词、负面提示词、种子、步数、CFG、采样器、调度器、降噪，是否超分。传LLM模型（API）检验图片是否不合规，随后直接传ComfyUI，接收图片，传LLM模型检验图片是否不合规，传前端。
---

3. 排队流程
 - 第一位用户点击生图按钮，正常等待图片生成，同一时刻第二位用户点击生图按钮，进行排队等待，待前一位用户生成完，随后进行正常等待。




## 注意事项
- 本项目只在本地部署，暂不考虑上公网，最多使用内网穿透进行演示
- LLM模型在生成提示词时要注意，这些本地模型是能够生成不合规图像的



## v0.2+ 想法池：
用户注册/登录，图片长期存储，收藏图片，历史记录，图片详情，超分，图像编辑，用户自建工作流



## 本机模型分类
E:\AI-Generation\stable-diffusion-webui-1.10.1\models\Stable-diffusion1`

### Anima
- [Anima_base-v1.0](https://civitai.red/models/2458426/anima) (anim)

### Illustrious
- [WAI-illustrious_v17.0](https://civitai.red/models/827184/wai-illustrious-sdxl) (anim)

### SDXL
- [AnythingXL_XL](https://civitai.red/models/9409/or-anything-xl) (anim)
- [JuggernautXL_Ragnarok](https://civitai.red/models/133005/juggernaut-xl) (realistic)

### SD1
- [Counterfeit_v3.0](https://civitai.red/models/4468/counterfeit-v30) (anim)
- [MajicMIX-realistic_v7](https://civitai.red/models/43331/majicmix-realistic) (realistic)


> *Anima模型生图需使用（Unet）工作流，配专属clip和vae。其余模型使用（Merge）工作流*



## 术语表
dsh：deepseek harness
不合规文本/图片：含色情，非法，血腥，极端暴力等内容

