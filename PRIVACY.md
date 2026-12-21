# Privacy policy

*Last updated: 21 December 2026*

OpenShareMouse shares one mouse, keyboard and clipboard between your own
computers on your local network. It is free, open-source software (MIT license)
made by Blue RnD.

## What we collect

Nothing. OpenShareMouse has no accounts, no analytics, no ads, no crash
reporting and no update checks. It never connects to our servers or to any
other internet service, and we never receive any information about you or your
computers.

## What stays on your computers

To do its job, OpenShareMouse handles the following, only between computers
on your network that use the same password:

- **Mouse movements, clicks, scrolling and key presses**, sent to the computer
  the pointer is currently on. This includes anything you type there,
  passwords included.
- **Clipboard contents** (text, formatting and images), when clipboard sharing
  is on.
- **Files and folders** you copy, paste or drag to another computer.
- **Computer names, network addresses and display sizes**, so the computers can
  find each other and line up their screens.

This traffic goes directly from one of your computers to another. It is
encrypted with AES-256-GCM using a key derived from your password. It is not
stored, except files you choose to copy, which are saved where you drop or
paste them.

Each computer keeps two files in its own application data folder:

- `config.json`: your settings, the computer's name and the shared password.
- `opensharemouse.log`: a short record of connections and events, for
  troubleshooting. It can include computer names, network addresses and the
  names of copied files. It records the size of clipboard contents but not the
  contents themselves, and not what you type. (The `--verbose` troubleshooting
  option, off by default, also records key names.) It is limited to about
  3 MB and older entries are deleted.

Nothing in these files leaves your computer unless you send it to someone
yourself, for example when reporting a problem.

Uninstalling the app removes the program. To remove your settings and log as
well, delete the `OpenShareMouse` folder in `%APPDATA%` (Windows) or
`~/Library/Application Support` (macOS).

## Network access

OpenShareMouse listens on TCP port 24850 and UDP port 24851 on your local
network, so your computers can find and reach each other. Its settings page is
served only to the same computer, at `http://127.0.0.1:24852/`.

## Children

OpenShareMouse collects no personal information from anyone, children
included.

## Changes

If this policy changes, the new version will be published here with a new
date. You can see every change in the project's history on GitHub.

## Contact

Questions about privacy: open an issue at
<https://github.com/jacksonkr/opensharemouse/issues>.
