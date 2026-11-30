"""Developer toolchain, interpreters, and compilers."""
from dynamic_shell_server import CommandSpec

def register(server, runtime):
    commands = [
        # --- Python Ecosystem ---
        ("shell_python3", "python3", "Run Python. Arbitrary code execution."),
        ("shell_pip", "pip", "Python package installer."),
        ("shell_pipx", "pipx", "Run Python binaries in isolated environments."),

        # --- C / C++ Toolchain ---
        ("shell_gcc", "gcc", "GNU C compiler."),
        ("shell_g++", "g++", "GNU C++ compiler."),
        ("shell_clang", "clang", "LLVM C compiler."),
        ("shell_cmake", "cmake", "Cross-platform make build system."),
        ("shell_make", "make", "GNU make utility for building packages."),

        # --- Alternative Runtimes ---
        ("shell_node", "node", "Node.js JavaScript runtime."),
        ("shell_lua", "lua", "Lua interpreter."),
        ("shell_ruby", "ruby", "Ruby interpreter."),

        # --- Package Managers ---
        ("shell_cargo", "cargo", "Rust package manager and build tool."),
        ("shell_npm", "npm", "Node.js package manager."),
    ]

    for name, executable, description in commands:
        runtime.register_command(
            server,
            CommandSpec(name, executable, description),
        )