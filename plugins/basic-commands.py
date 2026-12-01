"""A list of basic shell commands"""
# 3-5 argument tuples in this order (name, command, description, interactive true/false, ptty true/false)
# the last 2 options default to false if missing.
# uncomment  to enable command visibility
from pathlib import Path
from dynamic_shell_server import CommandSpec

def register(server, runtime):
    commands = [
        # text processing tools ---

#        ("shell_grep", "grep", "Search text with grep."),
        ("shell_ripgrep", "rg", "regex-based recursive search tool. grep replacment"),
        ("shell_sed", "sed", "filter and transform text streams"),
#        ("shell_ack", "ack", "search tool. grep replacement"),
        ("shell_jq", "jq", "a tool for processing JSON inputs."),
        ("shell_sort", "sort", "Sort lines of text files."),
#        ("shell_uniq", "uniq", "Report or omit repeated lines."),
        ("shell_wc", "wc", "Count lines, words, and bytes."),
#        ("shell_cut", "cut", "Remove sections from each line of files."),
        ("shell_tr", "tr", "Translate or delete characters."),
#        ("shell_column", "column", "Format input into multiple columns/tables."),
        ("shell_cat", "cat", "Read file contents."),
        ("shell_head", "head", "Read the beginning of files."),
        ("shell_tail", "tail", "Read the end of files."),
#        ("shell_diff", "diff", "Compare files line by line."),

        # File system tools ---
#        ("shell_pwd", "pwd", "Print the working directory."),
#        ("shell_basename", "basename", "Strip directory and suffix from filenames."),
#        ("shell_dirname", "dirname", "Strip non-directory suffix from file path."),
#        ("shell_find", "find", "Find files and directories."),
#        ("shell_stat", "stat", "Display file metadata."),
        ("shell_file", "file", "Identify file types."),
        ("shell_mkdir", "mkdir", "Create directories."),
        ("shell_ls", "ls", "List directory contents."),
#        ("shell_cd", "cd", "Change working directory." ),    # might not work as working directory is preset
        ("shell_cp", "cp", "Copy files or directories." ),
        ("shell_mv", "mv", "Move or rename files."),
        ("shell_rm", "rm", "Remove files or directories. Dangerous!"),
#        ("shell_sudo", "sudo", "Super User Do"),    # dangerous for a few reasons.
    ]
    for entry in commands:
        if len(entry) == 3:
            name, executable, description = entry
            spec = CommandSpec(name, executable, description)
        elif len(entry) == 4:
            name, executable, description, interactive = entry
            spec = CommandSpec(name, executable, description, interactive)
        elif len(entry) == 5:
            name, executable, description, interactive, use_pty = entry
            spec = CommandSpec(name, executable, description, interactive, use_pty)
        else:
            raise ValueError(f"Expected 3, 4, or 5 items in command tuple, got {len(entry)}: {entry!r}")

        runtime.register_command(server, spec)