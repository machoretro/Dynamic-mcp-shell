"""Network Tools"""
# 3-5 argument tuples in this order (name, command, description, interactive true/false, ptty true/false)
# uncomment  to enable command visibility
from dynamic_shell_server import CommandSpec

def register(server, runtime):
    commands = [
        ("shell_curl", "curl", "Make HTTP requests with curl. Network access"),
#        ("shell_wget", "wget", "Download resources with wget. Network access"),

        # --- DNS & Domain Information ---
#        ("shell_dig", "dig", "DNS lookup utility for querying name servers."),
#        ("shell_nslookup", "nslookup", "Query internet name servers interactively or in script mode."),
#        ("shell_host", "host", "Simple utility for DNS lookups."),
#        ("shell_whois", "whois", "Client for the WHOIS directory service (domain ownership/registration)."),

        # --- Connectivity & Routing ---
        ("shell_ping", "ping", "Send ICMP ECHO_REQUEST to network hosts."),
#        ("shell_traceroute", "traceroute", "Print the route packets take to network host."),
#        ("shell_tracepath", "tracepath", "Trace path to network host discovering MTU along the way."),
        
        # --- Sockets, Ports & Connections ---
 #       ("shell_ss", "ss", "Another utility to investigate sockets (fast modern netstat replacement)."),
 #       ("shell_netstat", "netstat", "Print network connections, routing tables, and interface statistics."),
        ("shell_nc", "nc", "Arbitrary TCP and UDP connections and listens (netcat)."),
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