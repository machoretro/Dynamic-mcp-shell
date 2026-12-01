"""Developer toolchain, interpreters, and compilers."""
# uncomment to enable function visability
from dynamic_shell_server import CommandSpec

def register(server, runtime):
    commands = [
        ("shell_env", "env", "Print environment variables."),
        ("shell_ps", "ps", "process status. example 'ps faux'"),
        # --- Runtimes ---
        ("shell_python3", "python3", "Run Python. Arbitrary code execution!"),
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
    ]

    for name, executable, description in commands:
        runtime.register_command(
            server,
            CommandSpec(name, executable, description),
        )