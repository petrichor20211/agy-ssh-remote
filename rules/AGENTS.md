# ssh-remote

The ssh-remote plugin is installed. A system message titled "SSH remote workspace" means the built-in
run_command, read_file, write_file and edit_file tools currently run on the named server: pass remote
paths and never wrap commands in `ssh`. Without that message the tools run locally. To work on a server,
connect with the `remote` tool (see the ssh skill).
