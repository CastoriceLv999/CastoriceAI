"""User-facing strings of the agent engine, in zh-CN and en-US (ROADMAP section 8.4).

They live in one table so they can move to the frontend's i18n files later. Strings marked
"to the model" are sent to the model, not shown to the user.
"""

DEFAULT_LANGUAGE = 'zh-CN'
LANGUAGES = ('zh-CN', 'en-US')

_TEXT = {
    'zh-CN': {
        'step.done': '已完成',
        'step.failed': '此步骤失败：{reason}',
        'step.declined': '已拒绝执行此步骤',
        'step.cancelled': '已停止',
        'web_search.found': '找到 {count} 个来源',
        'web_search.none': '未找到来源',
        'web_extract.read': '已读取 {count} 个网页',
        'run_code.done': '代码已运行',
        'images.found': '找到 {count} 张图片',
        'images.none': '未找到图片',
        'documents.found': '找到 {count} 段相关内容',
        'documents.none': '未找到相关内容',
        'documents.missing': '本轮没有可检索的文档，请先上传文档',
        'ocr.done': '已识别 {count} 个字符',
        'ocr.none': '图片中未识别到文字',
        'ocr.missing': '本轮没有图片附件',
        'image.done': '已生成 {count} 张图片',
        'image.none': '模型未返回图片',
        'video.queued': '已提交，排队中',
        'video.running': '正在生成，已用时 {seconds} 秒',
        'video.done': '已生成 {seconds} 秒视频',
        'video.failed': '视频生成失败',
        'video.status_error': '无法查询视频任务状态：{reason}',
        'chart.done': '已绘制图表：{title}',
        'file.not_attached': '本轮没有 file_id 为 {file_id} 的{kind}附件',
        'kind.image': '图片',
        'kind.document': '文档',
        'attachments.list': '用户在本轮附加了以下文件；调用工具时用 file_id 指明文件：\n{files}',  # to the model
        'reason.unknown': '未知原因',
        'reason.timeout': '超过 {seconds} 秒仍未完成',
        'tool.declined': '用户拒绝了此操作。',  # to the model
        'tool.failed_twice': '“{tool}”连续两次失败，本轮已停止。原因：{reason}',
        'turn.final_step': '本轮的步骤已用完。不要再调用工具，请直接根据已有信息回答；如果还缺少信息，简要说明缺少什么。',  # to the model
        'turn.max_steps': '已达到本轮最多 {count} 步的上限。',
        'turn.budget': '本轮费用已达到上限（{cap} {currency}）。',
        'turn.daily_budget': '今日费用已达到上限（{cap} {currency}），可在设置中调整。',
        'tool.over_budget': '此操作预计花费 {amount} {currency}，超出剩余额度 {left} {currency}，因此未执行。可在设置中调整费用上限。',
        'turn.internal': '内部错误：{name}',
    },
    'en-US': {
        'step.done': 'Done',
        'step.failed': 'Step failed: {reason}',
        'step.declined': 'Declined',
        'step.cancelled': 'Stopped',
        'web_search.found': 'Sources found: {count}',
        'web_search.none': 'No sources found',
        'web_extract.read': 'Web pages read: {count}',
        'run_code.done': 'Code ran',
        'images.found': 'Images found: {count}',
        'images.none': 'No images found',
        'documents.found': 'Passages found: {count}',
        'documents.none': 'No relevant passages found',
        'documents.missing': 'No documents are attached to this turn; upload one first',
        'ocr.done': 'Characters recognized: {count}',
        'ocr.none': 'No text found in the image',
        'ocr.missing': 'No images are attached to this turn',
        'image.done': 'Images generated: {count}',
        'image.none': 'The model returned no images',
        'video.queued': 'Submitted; waiting in the queue',
        'video.running': 'Generating; {seconds} s so far',
        'video.done': 'Generated a {seconds}-second video',
        'video.failed': 'Video generation failed',
        'video.status_error': 'Could not check the video task: {reason}',
        'chart.done': 'Chart drawn: {title}',
        'file.not_attached': 'No {kind} with file_id {file_id} is attached to this turn',
        'kind.image': 'image',
        'kind.document': 'document',
        'attachments.list': 'The user attached these files to this turn; pass file_id to tools to name a file:\n{files}',  # to the model
        'reason.unknown': 'unknown reason',
        'reason.timeout': 'did not finish within {seconds} s',
        'tool.declined': 'The user declined this action.',  # to the model
        'tool.failed_twice': '"{tool}" failed twice in a row, so this turn stopped. Reason: {reason}',
        'turn.final_step': ('This turn has no steps left. Do not call tools; answer now from the information '
                            'you already have. If something is still missing, say briefly what.'),  # to the model
        'turn.max_steps': 'Reached the limit of {count} steps for this turn.',
        'turn.budget': 'This turn reached its cost cap ({cap} {currency}).',
        'turn.daily_budget': 'Today\'s cost cap is reached ({cap} {currency}). You can change it in Settings.',
        'tool.over_budget': ('This action would cost about {amount} {currency}, more than the {left} {currency} left under the '
                             'cost caps, so it did not run. You can change the caps in Settings.'),
        'turn.internal': 'Internal error: {name}',
    },
}


def language(lang: str | None) -> str:
    return lang if lang in _TEXT else DEFAULT_LANGUAGE


def text(lang: str | None, key: str, **values: object) -> str:
    return _TEXT[language(lang)][key].format(**values)
