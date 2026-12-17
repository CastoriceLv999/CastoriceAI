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
        'files.no_folders': '用户还没有授权任何文件夹，请给出要查看的文件夹的完整路径',
        'files.whole_drive': '不能查看整个磁盘 {path}，请给出其中的文件夹',
        'files.ask_folder': '查看未授权的文件夹，并读取其中的文件（只读）：\n{path}',  # approval card
        'files.ask_file': '读取未授权位置的文件（只读）：\n{path}',  # approval card
        'files.ask_always_folder': '\n选择“始终允许”会把此文件夹加入无需询问即可读取的文件夹。',  # approval card
        'files.ask_always_file': '\n选择“始终允许”会把所在的文件夹 {folder} 加入无需询问即可读取的文件夹。',  # approval card
        'files.network': '不能读取网络路径或设备路径：{path}',
        'files.bad_path': '无法使用路径“{path}”，请用 list_folder 返回的完整路径',
        'files.protected': '{path} 可能含有密钥或密码，不能读取',
        'files.not_found': '找不到 {path}',
        'files.similar': '。同一文件夹中名称相近的有：{names}',
        'files.not_folder': '{path} 不是文件夹',
        'files.not_file': '{path} 是文件夹，不是文件',
        'files.unsupported': '无法以文字读取 {name}',
        'files.too_large': '{name} 超过 {size} MB，不能读取',
        'files.no_text': '{name} 中没有可读取的文字，可能是扫描件',
        'files.past_end': '{name} 只有 {total} 个字符，start 超出了范围',
        'files.unreadable': '无法读取 {path}：{reason}',
        'files.read': '已读取 {name}（{total} 字）',
        'files.read_part': '已读取 {name} 的第 {first}–{end} 字（共 {total} 字）',
        'files.listed': '列出 {count} 项',
        'files.listed_part': '列出前 {count} 项，还有更多',
        'files.empty': '没有找到文件',
        'folders.list': ('用户已授权你只读访问以下文件夹，无需确认：\n{folders}\n{known}'
                         '先用 list_folder 查看其中有哪些文件（可用 recursive 查看子文件夹），再用 read_file 读取需要的文件。'
                         '其他位置也能打开：你调用 list_folder 或 read_file 时，应用会弹出确认框请用户选择，所以不用先在回答中征求许可。'
                         '用户请你查看某个位置，或问你能否查看时，直接调用工具。'
                         '需要同一文件夹中的多个文件时，先用 list_folder 查看该文件夹，确认一次即可。'
                         '只使用用户给出、工具返回或本说明中的路径，不要猜测；~ 表示用户的主文件夹。'),  # to the model
        'folders.more': '\n另有 {more} 个已授权的文件夹未列出：不带 path 调用 list_folder 可列出全部，pattern 可按路径中的任意部分筛选。',  # to the model
        'folders.none': ('用户还没有授权文件夹。\n{known}'
                         'list_folder 和 read_file 可以按完整路径打开文件夹和文件（只读）：你调用工具时，应用会弹出确认框请用户选择，'
                         '所以不用先在回答中征求许可。用户请你查看某个位置，或问你能否查看时，直接调用工具。'
                         '需要同一文件夹中的多个文件时，先用 list_folder 查看该文件夹，确认一次即可。'
                         '只使用用户给出、工具返回或本说明中的路径，不要猜测；~ 表示用户的主文件夹。'),  # to the model
        'folders.known': '用户的常用文件夹：\n{folders}\n',  # to the model
        'folders.item': '- {name}：{path}',  # to the model
        'folders.desktop': '桌面',  # to the model
        'folders.documents': '文档',  # to the model
        'folders.downloads': '下载',  # to the model
        'web.no_key': '{service}需要百炼 API Key，请在设置中填写',
        'web.unreachable': '无法连接百炼{service}：{reason}',
        'web.http': '百炼{service}返回 HTTP {status}：{reason}',
        'web.bad_reply': '无法解析百炼{service}的返回',
        'web.failed': '百炼{service}失败：{reason}',
        'service.search': '联网搜索',
        'service.extract': '网页读取',
        'search.no_sources': '搜索没有找到网页来源',
        'search.prompt': ('今天是 {date}。请联网搜索：{query}\n\n根据搜索结果写一份摘要（不超过 600 字）：只写结果中的事实，'
                          '保留具体的数字、日期、版本号和名称。结果中没有的内容不要补充；如果来源说法不一致，请指出。'),  # to the search model
        'extract.prompt': '请用 web_extractor 工具读取以下网页：\n{urls}\n\n{goal}然后简要说明每个网页的主要内容，只写网页中的内容。',  # to the search model
        'extract.goal': '需要了解：{question}\n',  # to the search model
        'extract.not_read': '没能读取这些网页',
        'file.not_attached': '本轮没有 file_id 为 {file_id} 的{kind}附件',
        'kind.image': '图片',
        'kind.document': '文档',
        'attachments.list': '用户在本轮附加了以下文件；调用工具时用 file_id 指明文件：\n{files}',  # to the model
        'citations.note': ('工具结果中的来源带有编号，如 c1。回答中用到某个来源的内容时，在该句末尾用方括号写上它的编号，'
                           '例如：营收增长了 12%[c1]。用到多个来源就依次写出：[c1][c3]。只写工具结果中出现过的编号，不要编造；'
                           '不要在回答末尾另列来源清单，应用会显示来源。'),  # to the model
        # At the end of a tool result that cites sources, next to their ids: small models follow the note above
        # far more often when it is repeated there (ROADMAP 6.3).
        'citations.reminder_one': '回答中用到本结果内容的句子，在句末写上 {id}。',  # to the model
        'citations.reminder_many': '回答中用到本结果内容的句子，在句末写上所用来源的编号：{ids}。',  # to the model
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
        'turn.context_full': ('本机模型的上下文窗口只有 {size} 个 token，这一轮需要 {needed} 个。请在 Ollama 设置中调大'
                              '上下文长度（Context length，Agent 建议 32k），或开始新对话、减少附件。'),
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
        'files.no_folders': 'The user has not granted any folders; give the full path of the folder to list',
        'files.whole_drive': 'Cannot list the whole drive {path}; name a folder on it',
        'files.ask_folder': 'Open a folder that is not granted, and read the files in it (read-only):\n{path}',  # approval card
        'files.ask_file': 'Read a file outside the granted folders (read-only):\n{path}',  # approval card
        'files.ask_always_folder': '\n"Always allow" adds this folder to the folders read without asking.',  # approval card
        'files.ask_always_file': '\n"Always allow" adds the folder that holds it, {folder}, to the folders read without asking.',  # approval card
        'files.network': 'Network and device paths cannot be read: {path}',
        'files.bad_path': 'Cannot use the path "{path}"; use a full path as list_folder returns it',
        'files.protected': '{path} may hold keys or passwords, so it cannot be read',
        'files.not_found': '{path} was not found',
        'files.similar': '. Similar names in the same folder: {names}',
        'files.not_folder': '{path} is not a folder',
        'files.not_file': '{path} is a folder, not a file',
        'files.unsupported': '{name} cannot be read as text',
        'files.too_large': '{name} is larger than {size} MB, so it cannot be read',
        'files.no_text': '{name} has no readable text; it may be a scan',
        'files.past_end': '{name} has only {total} characters; start is past the end',
        'files.unreadable': 'Could not read {path}: {reason}',
        'files.read': 'Read {name} ({total} characters)',
        'files.read_part': 'Read characters {first}–{end} of {total} in {name}',
        'files.listed': 'Listed {count} items',
        'files.listed_part': 'Listed the first {count} items; there are more',
        'files.empty': 'No files found',
        'folders.list': ('The user has given you read-only access to these folders, without asking:\n{folders}\n{known}'
                         'Use list_folder to see what is in them (recursive also lists subfolders), then read_file to read '
                         'the files you need. Other locations can be opened too: when you call list_folder or read_file on '
                         'one, the app asks the user on an approval card, so do not ask for permission in your reply first. '
                         'When the user asks you to look at a location, or whether you can, call the tool. When you need '
                         'several files from one folder, list that folder first so that one approval covers them. Use only '
                         'paths the user gave, a tool returned or these instructions name, never guessed ones; ~ is the '
                         'user\'s home folder.'),  # to the model
        'folders.more': ('\nGranted folders not listed here: {more}. Call list_folder without a path to list them all; '
                         'pattern filters them by any part of the path.'),  # to the model
        'folders.none': ('The user has not granted any folders.\n{known}'
                         'list_folder and read_file can open a folder or file by its full path (read-only): when you call '
                         'one, the app asks the user on an approval card, so do not ask for permission in your reply first. '
                         'When the user asks you to look at a location, or whether you can, call the tool. When you need '
                         'several files from one folder, list that folder first so that one approval covers them. Use only '
                         'paths the user gave, a tool returned or these instructions name, never guessed ones; ~ is the '
                         'user\'s home folder.'),  # to the model
        'folders.known': 'The user\'s common folders:\n{folders}\n',  # to the model
        'folders.item': '- {name}: {path}',  # to the model
        'folders.desktop': 'Desktop',  # to the model
        'folders.documents': 'Documents',  # to the model
        'folders.downloads': 'Downloads',  # to the model
        'web.no_key': 'DashScope {service} needs an API key (Model Studio); add it in Settings',
        'web.unreachable': 'Could not reach DashScope {service}: {reason}',
        'web.http': 'DashScope {service} returned HTTP {status}: {reason}',
        'web.bad_reply': 'Could not read the reply from DashScope {service}',
        'web.failed': 'DashScope {service} failed: {reason}',
        'service.search': 'web search',
        'service.extract': 'page reading',
        'search.no_sources': 'The search found no web sources',
        'search.prompt': ('Today is {date}. Search the web for: {query}\n\nFrom the results, write a digest (at most 400 '
                          'words) of only the facts they contain. Keep exact numbers, dates, version numbers and names. '
                          'Do not add anything the results do not say; if sources disagree, say so.'),  # to the search model
        'extract.prompt': ('Read these web pages with the web_extractor tool:\n{urls}\n\n{goal}Then say briefly what each '
                           'page is about, using only what the pages say.'),  # to the search model
        'extract.goal': 'What to find out: {question}\n',  # to the search model
        'extract.not_read': 'The pages could not be read',
        'file.not_attached': 'No {kind} with file_id {file_id} is attached to this turn',
        'kind.image': 'image',
        'kind.document': 'document',
        'attachments.list': 'The user attached these files to this turn; pass file_id to tools to name a file:\n{files}',  # to the model
        'citations.note': ('Sources in tool results carry ids such as c1. When a sentence of your answer uses a source, end '
                           'the sentence with its id in square brackets, for example: Revenue grew 12% [c1]. For several '
                           'sources write each id: [c1][c3]. Use only ids that appear in tool results and never invent '
                           'one; do not add a list of sources at the end, the app shows them.'),  # to the model
        'citations.reminder_one': 'End each sentence of your answer that uses this result with {id}.',  # to the model
        'citations.reminder_many': 'End each sentence of your answer that uses this result with the ids of the sources it uses: {ids}.',  # to the model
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
        'turn.context_full': ("The local model's context window holds {size} tokens, but this turn needs {needed}. "
                              "Increase the context length in Ollama's settings (32k suits the Agent), or start a new "
                              'conversation with fewer attachments.'),
    },
}


def language(lang: str | None) -> str:
    return lang if lang in _TEXT else DEFAULT_LANGUAGE


def text(lang: str | None, key: str, **values: object) -> str:
    return _TEXT[language(lang)][key].format(**values)
