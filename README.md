![A telephone receiver and an open book connected by a glowing voice waveform](assets/telaina-hero.jpg)

# Telaina

Aina answers a telephone call and talks about books.

- The voice is the xAI Realtime API (speech to speech).
- The books are a local folder in the [Bookworm](https://github.com/Flopsstuff/bookworm) layout.
- The telephone is the modem from [Telaius](https://github.com/Flopsstuff/telaius).

**Status:** The conversation works on a Mac with a microphone and headphones. The service for incoming calls runs on the Raspberry Pi. A real incoming call is not tested yet.

## Setup

Python 3.11 or later is necessary.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[local]'
cp .env.example .env
cp prompts/aina-phone.example.md prompts/aina-phone.md
```

The `local` extra installs the microphone and headphone support (PortAudio). Write your xAI key into `.env` as `XAI_API_KEY`. Git ignores this file.

`prompts/aina-phone.md` is the system prompt that the model gets. Git ignores this file also. The example is a short prompt that works. Change your copy to give Aina her character and her rules.

## Books

Put each book into `books/<shelf>/<id>/`. A book has three files:

| File | Contents |
|---|---|
| `<id>.txt` | The full text. All line numbers refer to this file. |
| `<id>.card.md` | The map of the book: sections with line numbers, characters, storylines, ideas. |
| `<id>.book.json` | The data that Bookworm extracted. The catalog comes from this file. |

Git ignores the `books/` folder. There are two procedures to fill it.

### Get the books from Google Drive

`telaina sync` downloads the books from the Bookworm folder on Google Drive. Use this command to start the library on a new computer, and again when Bookworm adds a book.

```bash
.venv/bin/telaina sync              # all books
.venv/bin/telaina sync 3703065      # only this book
.venv/bin/telaina sync --dry-run    # show the changes, write nothing
```

The command connects to Google Drive through the n8n webhook of Bookworm ("Tool: Google Drive"). A Google account is not necessary on this computer. Set three variables in `.env`:

| Variable | Contents |
|---|---|
| `TELAINA_DRIVE_URL` | The address of the webhook. |
| `TELAINA_DRIVE_TOKEN` | The token of the webhook. The command sends it in the `X-Drive-Token` header. |
| `TELAINA_DRIVE_FOLDER` | The ID of the `/books` folder on Google Drive. |

The command does these steps:

1. It finds each book folder on each shelf.
2. It downloads the three files of each book. It ignores all other files.
3. It skips a file that has the same size and modification time as the file on Google Drive.
4. It builds `books/catalog.json`.

The command does not delete files. If a book is not on Google Drive, the local copy stays, and the command reports it. If a book has no `txt` or no `book.json` file on Google Drive, the command skips it.

### Add the books manually

Copy the files into `books/<shelf>/<id>/`. Then build the catalog:

```bash
.venv/bin/telaina catalog
```

This command writes `books/catalog.json`. Run it again each time you add a book.

## Commands

| Command | Function |
|---|---|
| `telaina talk` | Starts a conversation through the microphone and headphones. Press Ctrl+C to stop. |
| `telaina probe "question" ...` | Starts a conversation without a microphone. Aina says hello and answers each typed line. |
| `telaina serve` | Answers incoming telephone calls through the modem. |
| `telaina sync` | Downloads the books from Google Drive and builds the catalog. |
| `telaina catalog` | Builds `books/catalog.json` from the `book.json` file of each book. |
| `telaina prompt` | Prints the instructions that the model gets, with the catalog. |
| `telaina devices` | Shows the audio devices. |

Use headphones with `talk`. There is no echo cancellation. With loudspeakers, Aina hears her own voice and stops.

`--input-device` and `--output-device` select a device by number or by a part of its name. `--voice` selects the xAI voice. `--speed` sets the speed of the speech.

`probe` is the live test. It connects to the real xAI service. The terminal shows each line, each tool call and its duration. The command saves the voice of Aina to `recordings/probe.wav`. Each run costs money, as a short conversation does.

## Telephone calls on the Raspberry Pi

`telaina serve` answers incoming calls through the SIM7600 modem. Each call is the same conversation as `telaina talk`. The modem replaces the microphone and the headphones.

### Installation

The modem must work with Telaius first: the udev rule, the `dialout` group and the firmware. Refer to the Telaius documentation.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[phone]'
cp .env.example .env                 # write XAI_API_KEY and the three TELAINA_DRIVE_ variables
cp prompts/aina-phone.example.md prompts/aina-phone.md   # or copy your own prompt
.venv/bin/telaina sync               # get the books
.venv/bin/telaina serve              # answer calls; press Ctrl+C to stop
```

The `phone` extra installs Telaius from GitHub. Telaina uses its modem ports, its audio aligner and its modem lock.

To run the service in the background, use the systemd user unit:

```bash
mkdir -p ~/.config/systemd/user
cp deploy/telaina.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user start telaina       # until the next restart of the computer
systemctl --user enable telaina      # and at each start of the computer
journalctl --user -u telaina -f      # the log
```

### Sequence of a call

1. The service waits for `RING` on the second AT port of the modem (USB interface 3). During this time it does not use the ports of Telaius and does not hold the modem lock.
2. The modem rings. The service reads the number of the caller from `+CLIP`.
3. The service takes the modem lock. If Telaius has a call in progress, the service does not answer.
4. The service opens the xAI session. If xAI is not available, the service does not answer, and the caller hears the ring tone.
5. The service answers with `ATA` and starts the call audio. It tries the 16 kHz relay on the module first. If the relay sends no audio in 2.5 seconds, the service uses USB audio at the rate of the modem, and it uses USB audio for all subsequent calls.
6. Aina says hello first. The conversation continues until Aina or the caller ends the call, or until the time limit.
7. The service ends the call, releases the modem and writes the record of the call.

### Records of calls

The service writes the log of calls into the `calls/` folder. Git ignores this folder.

| File | Contents |
|---|---|
| `calls/calls.log` | One line for each call, also for a call that Aina did not answer. The oldest call is first. |
| `calls/<date>_<time>_<digits>.md` | One file for each answered call: the data of the call and the full dialogue. The name has the start time and the last three digits of the number. |

A line of `calls.log` has these fields, with a tab between them: the start time, the number of the caller, the duration, the code for the end of the call, the audio path, the books, the name of the file of the call.

The file of a call shows each line of the dialogue with its time from the start. It also shows each search in a book at the position where Aina made it:

```text
[0:07] Звонящий: В какое насекомое превращается герой?
[0:08] Аина: Секунду, загляну в книгу.
[0:08]     → search_book(145023, «насекомое жук») · 3137 знаков · 15 мс
[0:12] Аина: Кафка его не называет: в книге это «страшное насекомое».
```

With `TELAINA_RECORD=1` the service also keeps the audio of the two sides, with the same name: `.caller.wav` and `.aina.wav`. The log of the service (`journalctl`) shows only the last three digits of a number.

### Configuration of calls

| Variable | Default | Function |
|---|---|---|
| `TELAINA_CALLERS` | empty | The numbers that can call, with commas between them. If the value is empty, Aina answers all numbers. |
| `TELAINA_MAX_SECONDS` | `600` | The maximum duration of a call in seconds. |
| `TELAINA_AUDIO` | `auto` | The call audio: `auto`, `relay` or `usb`. |
| `TELAINA_RECORD` | `0` | The value `1` keeps the audio of the two sides of each call. |
| `TELAINA_CALLS_DIR` | `calls` | The folder for the records of calls. |

## Structure

| File | Function |
|---|---|
| `prompts/aina-phone.example.md` | An example of the system prompt. The real prompt is `prompts/aina-phone.md`, a local file that git ignores. The file contains only the prompt, with `{catalog}` at the position of the list of books. |
| `telaina/prompt.py` | Puts the catalog in the place of `{catalog}` at the start of each conversation. |
| `telaina/books.py` | The book base: the `BookStore` interface and its file system implementation. |
| `telaina/sync.py` | The download of the books from Google Drive. |
| `telaina/tools.py` | The tools of Aina: `open_book`, `search_book`, `read_book`, `end_call`. |
| `telaina/realtime.py` | The xAI Realtime session: setup, events, interruptions, tool calls. |
| `telaina/audio.py` | The audio of this computer. On the Raspberry Pi, the modem replaces it. |
| `telaina/phone.py` | The incoming calls through the modem. |
| `telaina/calllog.py` | The log of calls. |
| `deploy/telaina.service` | The systemd user unit for `telaina serve`. |
| `telaina/talk.py`, `telaina/cli.py` | The conversation and the `telaina` command. |

The system prompt does not change when you add books. The list of books comes from `books/catalog.json`.

## Configuration

Set these variables in `.env` or in the environment. Command options override them.

| Variable | Default | Function |
|---|---|---|
| `XAI_API_KEY` | none | The xAI API key. Necessary. |
| `TELAINA_VOICE` | `luna` | The xAI voice: a built-in voice or a custom voice ID. |
| `TELAINA_SPEED` | `1.2` | The speed of the speech, from 0.7 to 1.5. The value 1.0 is the usual speed of the voice. |
| `TELAINA_RATE` | `16000` | The PCM sample rate in Hz. |
| `TELAINA_BOOKS_DIR` | `books` | The folder with the books. |
| `TELAINA_PROMPT_FILE` | `prompts/aina-phone.md` | The prompt file. |
| `TELAINA_ENV_FILE` | `.env` | Another file with the variables. |

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

The tests examine the book base, the catalog, the prompt and the tools. They use a small book in a temporary folder. The tests do not replace xAI with a fake server. Use `telaina probe` to test the connection to xAI.

## License

MIT. Refer to [LICENSE](LICENSE).

The books are not a part of this repository. Their texts belong to their authors and publishers.
