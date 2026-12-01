"""Network Tools"""
# uncommon to enable function visibility.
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

    for name, executable, description in commands:
        runtime.register_command(
            server,
            CommandSpec(name, executable, description),
        )