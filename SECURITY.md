# Security

Only the latest release gets fixes.

## Report a problem

Please [report it privately on GitHub](https://github.com/dbeglaryan/frostflow/security/advisories/new) and not in a public issue. Say what can happen, how to repeat it, and which version and system you use.

Good examples are: a link, file name or web page that runs code or writes outside the download folder, a login or header that reaches another site or the log, or a web page that can use the window or the local server.

## What FrostFlow does to protect you

- The server of the window answers only the window itself, on `127.0.0.1`. The page may load nothing from outside except pictures of videos and of files it found, and shows text from web pages as text.
- `frostflow server` listens on `127.0.0.1` and needs a token for every request. If you let other devices in with `--host`, the traffic is not encrypted.
- Headers and logins go only to the site they were entered for, and are not saved.
- Browser cookies are read only after you turn it on, or press the button for it, in Settings.

## What you should know

- Whoever can read `~/.frostflow/api_token` can use the server. Delete the file and restart to get a new token.
- A `cookies.txt` file holds your logins. Keep it private and delete it when you no longer need it.
- A scheduled link is saved in `~/.frostflow/schedule.json` as you typed it. Do not schedule links that hold a login.
- `post_download_hooks` in `config.json` are commands that run on your computer. Add only commands you understand.
- Another program that runs as you can change your settings and talk to the window. FrostFlow cannot protect against that.
