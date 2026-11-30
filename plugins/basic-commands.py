"""A list of basic shell commands and their default permissions"""
# using deny blacklists the tool from running even if it asks and you agree, so the defult it to set allow then pick your risk instead of full blacklisting, because if full blacklisting why both having the entry?
from pathlib import Path
from dynamic_shell_server import CommandSpec

def register(server, runtime):
    commands = [
        ("shell_ls", "ls", "List directory contents."),
        ("shell_grep", "grep", "Search text with grep."),
        ("shell_ripgrep", "rg", "an ultra-fast, regex-based recursive search tool that automatically respects .gitignore and skips binary/hidden files, enabling rapid, low-noise code and text discovery across large repositories."),
        ("shell_find", "find", "Find files and directories."),
        ("shell_cat", "cat", "Read file contents."),
        ("shell_head", "head", "Read the beginning of files."),
        ("shell_tail", "tail", "Read the end of files."),
        ("shell_diff", "diff", "Compare files line by line."),
        ("shell_pwd", "pwd", "Print the working directory."),
        ("shell_stat", "stat", "Display file metadata."),
        ("shell_wc", "wc", "Count lines, words, and bytes."),
        ("shell_file", "file", "Identify file types."),
        ("shell_mkdir", "mkdir", "Create directories."),
        ("shell_cp", "cp", "Copy files or directories." ),
        ("shell_mv", "mv", "Move or rename files."),
        ("shell_rm", "rm", "Remove files or directories. Dangerous"),
        ("shell_curl", "curl", "Make HTTP requests with curl. Network access"),
        ("shell_wget", "wget", "Download resources with wget. Network access"),
        ("shell_jq", "jq", "a tool for processing JSON inputs."),
    ]
    for name, executable, description in commands:
        runtime.register_command(
            server,
            CommandSpec(name, executable, description),
        )
