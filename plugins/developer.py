"""Developer toolchain, interpreters, and compilers."""
# 3-5 argument tuples in this order (name, command, description, interactive true/false, ptty true/false)
# uncomment  to enable command visibility
from dynamic_shell_server import CommandSpec

def register(server, runtime):
    commands = [
        ("shell_env", "env", "Print environment variables."),
        ("shell_ps", "ps", "process status. example 'ps faux'"),
        # --- Runtimes ---
        ("shell_python3", "python3", "Run Python. Arbitrary code execution!"),
        ("shell_python3_pty", "python3", "Run Python interactively with pty. Arbitrary code execution!", "true" ,"true"),
#        ("shell_node", "node", "Node.js JavaScript runtime."),
#        ("shell_lua", "lua", "Lua interpreter."),
#        ("shell_ruby", "ruby", "Ruby interpreter."),

        # --- C / C++ Toolchains ---
#        ("shell_gcc", "gcc", "GNU C compiler."),
#        ("shell_g++", "g++", "GNU C++ compiler."),
#        ("shell_nvcc", "nvcc", "Cuda C++ C compiler."),
#        ("shell_clang", "clang", "LLVM C compiler."),
#        ("shell_cmake", "cmake", "Cross-platform make build system."),
#        ("shell_make", "make", "GNU make utility for building packages."),

        # --- Package Managers ---
#        ("shell_pip", "pip", "Python package installer."),
#        ("shell_pipx", "pipx", "Install Python binaries in isolated environments."),
#        ("shell_cargo", "cargo", "Rust package manager and build tool."),
#        ("shell_npm", "npm", "Node.js package manager."),

        # --- Git / Version Control ---
#        ("shell_git_status", "git status", "Show the working tree status."),
#        ("shell_git_diff", "git diff", "Show changes between commits, commit and working tree, etc."),
#        ("shell_git_log", "git log", "Show commit logs."),
#        ("shell_git_branch", "git branch", "List, create, or delete branches."),
#        ("shell_git_commit", "git commit", "Record changes to the repository."),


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