# linkedin-autoreply

Скилл для Claude Code: автоответы в LinkedIn на своём Маке. Раздаёт материалы по кодовому слову, отвечает по твоим правилам, отсеивает спам в заявках, напоминает о себе и зовёт тебя в Telegram, когда нужен человек.

```bash
git clone https://github.com/alexmanokhin/linkedin-autoreply ~/.claude/skills/linkedin-autoreply
```

Потом открой `claude` и напиши «Настрой мне автоответы в LinkedIn». Claude задаст вопросы, заполнит настройки и сначала включит предпросмотр: бот пишет, что отправил бы, и ничего не отправляет.

- Короткий гайд для удалённого Мака: [references/remote-mac.md](references/remote-mac.md)
- Почему бот устроен именно так: [references/lessons.md](references/lessons.md)

Нужны macOS, Google Chrome и подписка Claude. Ключи API не нужны. Журналы хранятся только на твоём Маке, тексты переписок уходят в Claude, чтобы составить ответ.

**Важно.** Правила LinkedIn запрещают автоматизацию, аккаунт могут ограничить. Используй на свой риск и только для ответов тем, кто написал сам. Бот зависит от разметки сайта и может сломаться, когда LinkedIn её поменяет. Проект не связан с LinkedIn.

**Статус: первая версия.** Чтение и предпросмотр проверены на настоящем LinkedIn, отправка на локальной копии его страниц. Начни с предпросмотра и сверь первые отправленные сообщения с самой перепиской.

## In English

A Claude Code skill that runs a LinkedIn auto-replier on your own Mac: it sends the promised material to people who left a keyword, answers replies by your playbook, filters pitches in connection requests, sends follow-ups and pings you in Telegram when a human is needed. It starts in preview mode and sends nothing until you switch it on. LinkedIn's terms prohibit automation, so your account may be restricted: use it at your own risk and only to answer people who contacted you first. Not affiliated with LinkedIn.

First version: reading and preview were tested on the real LinkedIn, sending was tested on a local copy of its pages. Start with the preview and check the first sent messages yourself.

MIT
