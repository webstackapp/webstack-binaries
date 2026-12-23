"""Tests one unpacked build on the system that runs this script.

    python check.py <item.json> <build folder>

It has its own file, with no other import than the standard library of Python
3.10, because it also runs in containers with an old system. It starts programs
in the same way as the app: with absolute paths, from a path with a space."""

import ctypes
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
GLIBC = re.compile(
    r"(lib(c|m|mvec|pthread|dl|rt|resolv|util|anl|BrokenLocale|nsl|thread_db)\.so\.\d+"
    r"|(/\S+/)?ld-linux-x86-64\.so\.2|linux-vdso\.so\.1)$"
)
# The programs of Node, pnpm and Bun are files of the vendor. A desktop has the
# first two libraries. The packages of the app install the third one.
SYSTEM = ("libstdc++.so.6", "libgcc_s.so.1", "libatomic.so.1")
# Modules that the config files of the app load.
APACHE_MODULES = """access_compat alias auth_basic authn_core authn_file authz_core authz_host authz_user autoindex deflate
    dir env expires filter headers log_config mime negotiation proxy proxy_http remoteip rewrite setenvif ssl proxy_fcgi
    slotmem_shm proxy_balancer lbmethod_bybusyness""".split()


def main():
    item = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    root = Path(sys.argv[2]).resolve()
    if not WINDOWS and os.getuid() == 0:
        os.setgroups([])
        os.setgid(1000)
        os.setuid(1000)
    with tempfile.TemporaryDirectory(prefix="ws check ", ignore_cleanup_errors=True) as folder:
        os.environ["HOME"] = folder
        test = Check(item, root, Path(folder).resolve())
        # The other tools are scripts, with parts for all systems.
        if any("with" not in c for c in test.layout.get("commands", [{}])):
            test.libraries()
        getattr(test, item["package"])()
    print(f"{item['key']}: {test.count} checks passed", flush=True)


class Check:
    def __init__(self, item, root, folder):
        self.build, self.root, self.folder = item["build"], root, folder
        self.layout = self.build["layout"]
        self.vendor = "node" in self.layout or "commands" in self.layout or item["package"] == "mysql"
        self.count = 0
        # No PATH: a build cannot use programs or DLL files of the system.
        # On Windows, `initdb` starts other programs with COMSPEC, and stops with an error if it finds no shell.
        names = ("SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "HOME", "LANG")
        self.env = {k: v for k, v in os.environ.items() if k in names}

    def equal(self, name, found, wanted):
        if found != wanted:
            raise SystemExit(f"FAILED: {name}\n  found:  {found}\n  wanted: {wanted}")
        self.count += 1

    def true(self, name, value, detail=""):
        if not value:
            raise SystemExit(f"FAILED: {name}\n{detail}")
        self.count += 1

    def run(self, *args, **options):
        """Runs a program. It must end with 0 and have no error text."""
        args = [str(a) for a in args]
        result = subprocess.run(args, capture_output=True, env=self.env, timeout=120, **options)
        text = result.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
        errors = result.stderr.decode("utf-8", "replace")
        self.true(" ".join(args), result.returncode == 0, f"exit code {result.returncode}\n{text}\n{errors}")
        self.errors = errors
        return text

    def path(self, key):
        path = self.root / self.layout[key]
        self.true(f"{key} is in the build", path.exists(), str(path))
        return path

    # --- Libraries: nothing from outside the build, only the system ---

    def libraries(self):
        if WINDOWS:
            return  # `self.env` has no PATH, so a missing DLL stops the program.
        for path in sorted(self.root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            with open(path, "rb") as f:
                magic = f.read(4)
            if magic == b"\x7fELF":
                self._linked_elf(path)
            elif magic == b"\xcf\xfa\xed\xfe":
                self._linked_macho(path)

    def _linked_elf(self, path):
        result = subprocess.run(["ldd", path], capture_output=True, text=True)
        if "not a dynamic executable" in result.stderr:
            return
        for line in result.stdout.splitlines():
            name, _, goal = line.strip().partition(" => ")
            name = name.split(" (")[0]
            inside = goal and Path(goal.split(" (")[0]).resolve().is_relative_to(self.root)
            system = GLIBC.match(name) or self.vendor and name in SYSTEM
            if name != "statically linked" and not system and not inside:
                raise SystemExit(f"FAILED: {path} uses {line.strip()}")

    def _linked_macho(self, path):
        # `otool -L` also gives the name of the library itself. That is not a
        # path that the system opens, and MySQL has some without a folder.
        own = self.run("otool", "-D", path).splitlines()[1:]
        for line in self.run("otool", "-L", path).splitlines()[1:]:
            name = line.strip().split(" (")[0]
            if name in own:
                continue
            if name.startswith("@loader_path/"):
                self.true(f"{path} uses {name}", (path.parent / name.removeprefix("@loader_path/")).is_file())
            elif name.startswith("@rpath/"):
                # The start of the program finds a wrong path.
                self.true(f"{path} uses {name}", any(self.root.rglob(Path(name).name)))
            elif not name.startswith(("/usr/lib/", "/System/")):
                raise SystemExit(f"FAILED: {path} uses {name}")
        self.run("codesign", "--verify", "--strict", path)

    # --- Servers ---

    def start(self, *args, port):
        self.log = open(self.folder / "server.log", "wb")
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
        self.server = subprocess.Popen(
            [str(a) for a in args], stdout=self.log, stderr=self.log, env=self.env, cwd=self.folder, **options
        )
        end = time.monotonic() + 30
        while time.monotonic() < end and self.server.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                self.count += 1
                return
            except OSError:
                time.sleep(0.1)
        self.fail_server("the server does not start")

    def fail_server(self, text):
        self.server.kill()
        self.server.wait()
        logs = [p.read_text("utf-8", "replace") for p in self.folder.glob("*.log")]
        raise SystemExit(f"FAILED: {text}\n" + "\n".join(logs))

    def stop(self):
        """Stops the server with the method of the catalog."""
        method = self.layout.get("stop", {"method": "terminate" if WINDOWS else "signal"})["method"]
        if method == "signal":
            self.server.send_signal(signal.SIGTERM)
        elif method == "event":
            self._set_event(f"ap{self.server.pid}_shutdown")
        elif method == "command":
            self.control(*self.layout["stop"]["command"])
        else:
            # The workers are child processes.
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.server.pid)], capture_output=True, check=True)
        try:
            code = self.server.wait(20)
        except subprocess.TimeoutExpired:
            self.fail_server("the server does not stop")
        self.log.close()
        if method != "terminate":
            self.true("the server stops with no error", code in (0, -signal.SIGTERM), f"exit code {code}")

    def control(self, program, *args):
        """Runs a command of the catalog, with the values of the server."""
        for word, value in self.words.items():
            args = [a.replace(f"{{{word}}}", str(value)) for a in args]
        self.run(self.root / program, *args)

    def _set_event(self, name):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenEventW.restype = ctypes.c_void_p
        handle = kernel.OpenEventW(2, False, name)
        self.true(f"the event {name}", handle)
        kernel.SetEvent(ctypes.c_void_p(handle))
        kernel.CloseHandle(ctypes.c_void_p(handle))

    def get(self, port, path="/", headers=None):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=30) as response:
                return response.read(), response.headers
        except OSError as e:
            self.fail_server(f"GET {path}: {e}")

    def site(self):
        site = self.folder / "site"
        (site / "sub").mkdir(parents=True)
        (site / "index.html").write_text("<p>it works</p>\n" * 200)
        return site

    def nginx(self):
        exe, port, site = self.path("server"), free_port(), self.site()
        self.run(exe, "-v")
        self.true("version", self.errors.strip().endswith(f"nginx/{self.build['version']}"), self.errors)
        for folder in ("tmp", "logs"):
            (self.folder / folder).mkdir()
        temp = "".join(f'  {k}_temp_path "{posix(self.folder / "tmp" / k)}";\n' for k in NGINX_TEMP)
        config = self.folder / "nginx.conf"
        config.write_text(
            f'daemon off;\npid "{posix(self.folder / "nginx.pid")}";\nerror_log "{posix(self.folder / "error.log")}";\n'
            f"events {{}}\nhttp {{\n{temp}  access_log off;\n  gzip on;\n  server {{\n"
            f'    listen 127.0.0.1:{port};\n    root "{posix(site)}";\n'
            f"    set_real_ip_from 127.0.0.1;\n    real_ip_header X-Forwarded-For;\n"
            f"    location /old {{ rewrite ^/old(.*)$ /index.html last; }}\n"
            f"    location ~ \\.php$ {{ fastcgi_pass 127.0.0.1:9; }}\n"
            f"    location /up/ {{ proxy_pass http://127.0.0.1:{port}/; }}\n  }}\n}}\n",
            "utf-8",
        )
        args = [exe, "-e", self.folder / "error.log", "-p", self.folder, "-c", config]
        self.run(*args, "-t")
        self.start(*args, port=port)
        self._pages(port, site)
        self.equal("proxy", self.get(port, "/up/")[0], (site / "index.html").read_bytes())
        self.stop()

    def _pages(self, port, site):
        """A file, a rewrite rule and compression."""
        page = (site / "index.html").read_bytes()
        self.equal("static file", self.get(port)[0], page)
        self.equal("rewrite", self.get(port, "/old/x")[0], page)
        headers = self.get(port, "/index.html", {"Accept-Encoding": "gzip"})[1]
        self.equal("compression", headers.get("Content-Encoding"), "gzip")

    def apache(self):
        exe, port, site = self.path("server"), free_port(), self.site()
        self.true("version", f"Apache/{self.build['version']} " in self.run(exe, "-v"))
        modules = self.path("modules")
        names = APACHE_MODULES if WINDOWS else ["mpm_event", "unixd", *APACHE_MODULES]
        builtin = set(re.findall(r"mod_(\w+)\.c", self.run(exe, "-l")))
        load = [n for n in names if n not in builtin]
        (site / ".htaccess").write_text("RewriteEngine On\nRewriteRule ^old/ /index.html [L]\n")
        (self.folder / "mime.types").write_text("text/html html\n")
        config = self.folder / "httpd.conf"
        config.write_text(
            "".join(f'LoadModule {n}_module "{posix(modules)}/mod_{n}.so"\n' for n in load)
            + f'ServerRoot "{posix(self.folder)}"\nServerName localhost\nListen 127.0.0.1:{port}\n'
            f'PidFile "{posix(self.folder / "httpd.pid")}"\nErrorLog "{posix(self.folder / "error.log")}"\n'
            f'DefaultRuntimeDir "{posix(self.folder)}"\nDocumentRoot "{posix(site)}"\nDirectoryIndex index.html\n'
            f'TypesConfig "{posix(self.folder / "mime.types")}"\n'
            f"AddOutputFilterByType DEFLATE text/html\n"
            f'<Directory "{posix(site)}">\n  AllowOverride All\n  Options FollowSymLinks\n  Require all granted\n</Directory>\n',
            "utf-8",
        )
        self.run(exe, "-f", config, "-t")
        # On Windows, `-X` would leave out the parent process, which has the event.
        self.start(exe, "-f", config, *([] if WINDOWS else ["-DFOREGROUND"]), port=port)
        self._pages(port, site)
        self.stop()

    def caddy(self):
        exe, port, site = self.path("server"), free_port(), self.site()
        self.true("version", self.run(exe, "version").startswith(f"v{self.build['version']} "))
        config = self.folder / "Caddyfile"
        config.write_text(
            f"{{\n  admin off\n  auto_https off\n  persist_config off\n}}\nhttp://127.0.0.1:{port} {{\n"
            f'  root "{posix(site)}"\n  rewrite /old/* /index.html\n  encode gzip\n  file_server\n}}\n',
            "utf-8",
        )
        args = ["--config", config, "--adapter", "caddyfile"]
        self.run(exe, "validate", *args)
        self.start(exe, "run", *args, port=port)
        self._pages(port, site)
        self.stop()

    def certutil(self):
        exe, database = self.path("certutil"), self.folder / "nssdb"
        database.mkdir()
        self.run(exe, "-d", f"sql:{database}", "-N", "--empty-password")
        self.run(exe, "-d", f"sql:{database}", "-A", "-t", "C,,", "-n", "Test CA", "-i", HERE / "data/ca.pem")
        listed = self.run(exe, "-d", f"sql:{database}", "-L")
        self.true("the certificate is in the database", re.search(r"^Test CA +C,, *$", listed, re.M), listed)
        self.run(exe, "-d", f"sql:{database}", "-D", "-n", "Test CA")

    # --- Node and package managers ---

    def node(self):
        node = self.path("node")
        self.equal("version", self.run(node, "--version").strip(), f"v{self.build['version']}")
        self._tools(node.parent)
        self.run(node, "-e", "require('https'); require('zlib').gzipSync('a'); new Intl.DateTimeFormat('it')")
        self.true("npm", re.match(r"\d+\.\d+", self._shell("npm --version")))
        self._package("npm install --offline --no-audit --no-fund", "npm run hello")
        self.true("npx", re.match(r"\d+\.\d+", self._shell("npx --version")))
        # The app adds its local certificate authority with this variable.
        self.env["NODE_EXTRA_CA_CERTS"] = str(HERE / "data/ca.pem")
        self.run(node, "-e", "require('https').globalAgent; require('tls').createSecureContext()")
        self.equal("errors with the extra certificate", self.errors, "")

        port, site = free_port(), self.site()
        script = self.folder / "server.js"
        script.write_text(
            "const { createServer } = require('http'), { readFileSync } = require('fs')\n"
            "createServer((_, res) => res.end(readFileSync(process.argv[3]))).listen(process.argv[2], '127.0.0.1')\n"
        )
        self.start(node, script, port, site / "index.html", port=port)
        self.equal("page", self.get(port)[0], (site / "index.html").read_bytes())
        self.server.kill()
        self.server.wait()

    def pnpm(self):
        self._tool("pnpm")
        self._package("pnpm install --offline", "pnpm run hello")

    def yarn(self):
        self._tool("yarn")
        modern = not self.build["version"].startswith("1.")
        if modern:
            # A project without this file is a part of a project in a folder above.
            (self.folder / "app/yarn.lock").write_text("")
            (self.folder / "app/.yarnrc.yml").write_text("nodeLinker: node-modules\nenableTelemetry: false\n")
        self._package("yarn install" if modern else "yarn install --offline", "yarn run hello")

    def bun(self):
        self._tool("bun")
        self._shell("bunx --help")
        self._package("bun install", "bun run hello")

    def composer(self):
        folder = self.root.parent / "php"
        php = Check(json.loads((folder / "item.json").read_text("utf-8")), folder / "build", self.folder)
        php._ini("php.ini", [e for e in php.build["extensions"] if e.get("default") and e["type"] != "builtin"])
        self.env.update(
            {"PHPRC": str(self.folder), "PHP_INI_SCAN_DIR": "", "OPENSSL_CONF": str(php.path("openssl_conf"))}
        )
        self._commands(php=php.path("php"))
        version = self._shell("composer --version --no-ansi")
        self.true("version", version.startswith(f"Composer version {self.build['version']} "), version)
        diagnose = self._shell("composer show --platform")
        self.true("PHP extensions", all(re.search(rf"^ext-{e} ", diagnose, re.M) for e in ("openssl", "zip")), diagnose)

        # A package from a folder, with no network.
        (self.folder / "dep").mkdir()
        (self.folder / "dep/composer.json").write_text('{"name": "test/dep", "autoload": {"files": ["dep.php"]}}')
        (self.folder / "dep/dep.php").write_text("<?php function dep() { return 'it works'; }\n")
        (self.folder / "app/hello.php").write_text("<?php require 'vendor/autoload.php'; echo dep(), PHP_EOL;\n")
        repositories = [{"type": "path", "url": "../dep"}, {"packagist.org": False}]
        package = {
            "repositories": repositories,
            "require": {"test/dep": "@dev"},
            "scripts": {"hello": "@php hello.php"},
        }
        (self.folder / "app/composer.json").write_text(json.dumps(package))
        self._shell("composer install --no-interaction")
        self.true("composer run hello", "it works" in self._shell("composer run hello"))
        self.equal("errors of PHP", self._start_errors(), "")

    def _tool(self, name):
        node = self.root.parent / "node" / ("node.exe" if WINDOWS else "bin/node")
        self._commands(node=node)
        self.equal("version", self._shell(f"{name} --version").strip(), self.build["version"])

    def _commands(self, **programs):
        """The commands of the catalog, in the same form as the app makes them."""
        commands = self.folder / "commands"
        commands.mkdir()
        for c in self.layout["commands"]:
            file = self.root / c["file"]
            self.true(f"{c['file']} is in the build", file.is_file())
            program = [*([programs[c["with"]]] if "with" in c else []), file, *c.get("args", ())]
            if WINDOWS:
                line = " ".join(f'"{p}"' for p in program)
                (commands / f"{c['name']}.cmd").write_text(f"@{line} %*\r\n", "utf-8")
            else:
                line = " ".join(f"'{p}'" for p in program)
                (commands / c["name"]).write_text(f'#!/bin/sh\nexec {line} "$@"\n')
                (commands / c["name"]).chmod(0o755)
        self._tools(commands, *(p.parent for p in programs.values()))

    def _tools(self, *folders):
        """The commands and the home folder that the package managers need."""
        system = [r"C:\Windows\System32"] if WINDOWS else ["/usr/bin", "/bin"]
        self.env["PATH"] = os.pathsep.join([*map(str, folders), *system])
        self.env.update({"CI": "true", "NO_COLOR": "1", "YARN_ENABLE_IMMUTABLE_INSTALLS": "false"})
        if WINDOWS:
            local = {"USERPROFILE": "", "APPDATA": "AppData/Roaming", "LOCALAPPDATA": "AppData/Local"}
            self.env.update({k: str(self.folder / v) for k, v in local.items()})
            self.env.update({"PATHEXT": ".COM;.EXE;.BAT;.CMD", "COMSPEC": r"C:\Windows\System32\cmd.exe"})

    def _shell(self, line):
        folder = self.folder / "app"
        folder.mkdir(exist_ok=True)
        result = subprocess.run(line, shell=True, capture_output=True, env=self.env, timeout=300, cwd=folder)
        text = result.stdout.decode("utf-8", "replace")
        errors = result.stderr.decode("utf-8", "replace")
        self.true(line, result.returncode == 0, f"exit code {result.returncode}\n{text}\n{errors}")
        return text

    def _package(self, install, script):
        """Installs a package from a folder, with no network, and runs a script."""
        (self.folder / "dep").mkdir()
        (self.folder / "dep/package.json").write_text('{"name": "dep", "version": "1.0.0"}')
        (self.folder / "dep/index.js").write_text("module.exports = 'it works'\n")
        app = self.folder / "app"
        app.mkdir(exist_ok=True)
        (app / "hello.js").write_text("console.log(require('dep'))\n")
        package = {"name": "app", "private": True, "scripts": {"hello": "node hello.js"}}
        (app / "package.json").write_text(json.dumps({**package, "dependencies": {"dep": "file:../dep"}}))
        self._shell(install)
        self.true(script, "it works" in self._shell(script))

    # --- Databases and other services ---

    def _sql_server(self, options):
        """Starts MySQL or MariaDB with a new data folder, and tests an account
        of a project, a backup and a restart."""
        exe, client = self.path("server"), self.path("client")
        data, port = self.folder / "da ta", free_port()
        self.words = {"port": port, "user": "root"}
        config = self.folder / "my.cnf"
        text = [
            "[mysqld]",
            f'basedir="{posix(self.root)}"',
            f'datadir="{posix(data)}"',
            f'lc-messages-dir="{posix(self.path("share"))}"',
            f'pid-file="{posix(self.folder / "server.pid")}"',
            f'tmpdir="{posix(self.folder)}"',
            f"port={port}",
            "bind-address=127.0.0.1",
            *options,
        ]
        if not WINDOWS:
            text.append(f'socket="{self.folder / "s.sock"}"')
        config.write_text("\n".join(text) + "\n", "utf-8")
        version = self.run(exe, "--no-defaults", "--version")
        # A MySQL package can have a fourth number, which the server does not show.
        number = ".".join(self.build["version"].split(".")[:3])
        self.true("version", re.search(rf"Ver {re.escape(number)}\b", version), version)
        yield config, data

        login = [client, "--no-defaults", "--host=127.0.0.1", f"--port={port}", "--batch", "--skip-column-names"]
        user = ["--user=shop", "--default-character-set=utf8mb4", "shop"]
        self.start(exe, f"--defaults-file={config}", port=port)
        self.run(*login, "--user=root", "-e", "ALTER USER root@localhost IDENTIFIED BY 'se cret'")
        self.env["MYSQL_PWD"] = "se cret"
        yield login
        self.run(*login, "--user=root", "-e", "CREATE DATABASE shop; GRANT ALL ON shop.* TO shop@'%'")
        self.env["MYSQL_PWD"] = "pass"
        table = "CREATE TABLE t (id INT PRIMARY KEY, name TEXT) ENGINE=InnoDB; INSERT INTO t VALUES (1, 'caffè')"
        self.run(*login, *user, "-e", table)
        dump = self.folder / "dump.sql"
        connection = ["--no-defaults", "--host=127.0.0.1", f"--port={port}", "--user=shop"]
        # MySQL 9.7 would write a line that only the user `root` can run.
        extra = [] if "init_sql" in self.layout else ["--set-gtid-purged=OFF"]
        self.run(self.path("dump"), *connection, *extra, "--no-tablespaces", f"--result-file={dump}", "shop")
        self.run(*login, *user, "-e", "DROP TABLE t")
        with open(dump, "rb") as file:
            self.run(*login, *user, stdin=file)
        self.env["MYSQL_PWD"] = "se cret"
        self.stop()
        self.start(exe, f"--defaults-file={config}", port=port)
        self.env["MYSQL_PWD"] = "pass"
        self.equal("the row after a restart", self.run(*login, *user, "-e", "SELECT name FROM t"), "caffè\n")
        self.env["MYSQL_PWD"] = "se cret"
        self.stop()

    def mysql(self):
        # PHP 7.3 and older need this method of login.
        old = self.build["version"].startswith("8.4.")
        steps = self._sql_server(["mysqlx=OFF", *(["mysql-native-password=ON"] if old else [])])
        config, _ = next(steps)
        self.run(self.path("server"), f"--defaults-file={config}", "--initialize-insecure")
        login = next(steps)
        method = "mysql_native_password" if old else "caching_sha2_password"
        self.run(*login, "--user=root", "-e", f"CREATE USER shop@'%' IDENTIFIED WITH {method} BY 'pass'")
        for _ in steps:
            pass

    def mariadb(self):
        steps = self._sql_server([])
        config, data = next(steps)
        data.mkdir()
        script = self.folder / "init.sql"
        # The same text as from the script `mariadb-install-db`.
        head = b"create database if not exists mysql;\nuse mysql;\nSET @auth_root_socket=NULL;\n"
        script.write_bytes(head + b"".join((self.root / p).read_bytes() for p in self.layout["init_sql"]))
        with open(script, "rb") as file:
            self.run(self.path("server"), f"--defaults-file={config}", "--bootstrap", stdin=file)
        login = next(steps)
        self.run(*login, "--user=root", "-e", "CREATE USER shop@'%' IDENTIFIED BY 'pass'")
        for _ in steps:
            pass

    def postgresql(self):
        if WINDOWS:
            # `initdb` fails in a folder with a non-ASCII name, but not with the 8.3 name of the folder (D-056).
            self.root = short_path(self.root)
        data, port = self.folder / "da ta", free_port()
        self.words = {"port": port, "data": data}
        version = self.run(self.path("server"), "--version")
        self.true("version", f"(PostgreSQL) {self.build['version']}" in version, version)
        password = self.folder / "password"
        password.write_text("se cret\n")
        locale = ["--encoding=UTF8", "--locale=C", "--locale-provider=icu", "--icu-locale=und"]
        access = ["--username=postgres", "--auth=scram-sha-256", f"--pwfile={password}"]
        self.run(self.path("init"), f"--pgdata={data}", *locale, *access)
        options = {
            "listen_addresses": "127.0.0.1",
            "port": port,
            "unix_socket_directories": "" if WINDOWS else self.folder,
        }
        with open(data / "postgresql.conf", "a", encoding="utf-8") as file:
            file.writelines(f"{k} = '{posix(v) if isinstance(v, Path) else v}'\n" for k, v in options.items())
        self.env.update({"PGHOST": "127.0.0.1", "PGPORT": str(port), "PGCLIENTENCODING": "UTF8"})
        admin = {"PGUSER": "postgres", "PGPASSWORD": "se cret"}
        shop = {"PGUSER": "shop", "PGPASSWORD": "pass", "PGDATABASE": "shop"}
        query = [self.path("client"), "--no-psqlrc", "--tuples-only", "--no-align", "--set=ON_ERROR_STOP=1"]
        self._start_postgresql(data, port)
        self.env.update(admin)
        for line in ("CREATE ROLE shop LOGIN PASSWORD 'pass'", "CREATE DATABASE shop OWNER shop"):
            self.run(*query, "-c", line)
        self.env.update(shop)
        # As in the app: on Windows, the arguments of a program are not UTF-8.
        sql = "CREATE EXTENSION pg_trgm; CREATE TABLE t (name text); INSERT INTO t VALUES ('CAFFÈ');"
        self.run(*query, input=sql.encode())
        dump = self.folder / "dump.sql"
        self.run(self.path("dump"), "--no-owner", f"--file={dump}")
        self.run(*query, "-c", "DROP TABLE t; DROP EXTENSION pg_trgm")
        self.run(*query, f"--file={dump}")
        self._stop_postgresql(data)
        self._start_postgresql(data, port)
        found = self.run(*query, "-c", "SELECT lower(name), xmlserialize(content xmlelement(name x) AS text) FROM t")
        self.equal("the row after a restart", found, "caffè|<x/>\n")
        self.run(*query, "-c", "SELECT count(*) FROM pg_timezone_names WHERE name = 'Europe/Rome'")
        self.run(self.path("restore"), "--version")
        self._stop_postgresql(data)

    def _start_postgresql(self, data, port):
        if not WINDOWS:
            self.start(self.path("server"), "-D", data, port=port)
            # The port opens before the server accepts a client.
            return self._wait_postgresql(data)
        # The account of the runner is an administrator, which the server
        # refuses. `pg_ctl` starts it with fewer rights, and ends when it is ready.
        control = self.root / self.layout["stop"]["command"][0]
        log = self.folder / "server.log"
        with open(log, "ab") as file:
            args = [str(control), "start", "-w", "-D", str(data)]
            code = subprocess.call(args, stdout=file, stderr=file, env=self.env, cwd=self.folder, timeout=60)
        self.true("the server starts", code == 0, log.read_text("utf-8", "replace"))

    def _wait_postgresql(self, data):
        """Waits for the status in the last line of `postmaster.pid`."""
        end = time.monotonic() + 20
        while not (data / "postmaster.pid").read_text("utf-8").rstrip().endswith("\nready"):
            if time.monotonic() > end:
                raise SystemExit("FAILED: the server does not become ready")
            time.sleep(0.1)

    def _stop_postgresql(self, data):
        if not WINDOWS:
            return self.stop()
        self.control(*self.layout["stop"]["command"])
        end = time.monotonic() + 20
        while (data / "postmaster.pid").exists():
            if time.monotonic() > end:
                raise SystemExit(
                    "FAILED: the server does not stop\n" + (self.folder / "server.log").read_text("utf-8", "replace")
                )
            time.sleep(0.1)

    def valkey(self):
        exe, port = self.path("server"), free_port()
        self.words = {"port": port}
        self.true("version", f"v={self.build['version']} " in self.run(exe, "--version"))
        config = self.folder / "server.conf"
        # The build for Windows wants a path relative to its folder (D-107).
        config.write_text(f"bind 127.0.0.1\nport {port}\nsave 60 1\ndaemonize no\n")
        client = [self.path("client"), "-h", "127.0.0.1", "-p", port]
        self.start(exe, "server.conf", port=port)
        self.equal("SET", self.run(*client, "SET", "k", "it works").strip(), "OK")
        self.stop()
        self.true("the file with the data", (self.folder / "dump.rdb").is_file())
        self.start(exe, "server.conf", port=port)
        self.equal("the value after a restart", self.run(*client, "GET", "k").strip(), "it works")
        self.stop()

    redis = valkey

    def mailpit(self):
        exe, web, port = self.path("server"), free_port(), free_port()
        version = self.run(exe, "version", "--no-release-check")
        self.true("version", f"v{self.build['version']} " in version, version)
        options = [f"--listen=127.0.0.1:{web}", f"--smtp=127.0.0.1:{port}", f"--database={self.folder / 'mail.db'}"]
        self.start(exe, *options, "--disable-version-check", port=web)
        # PHP on macOS and Linux sends mail with this command.
        message = b"From: a@example.test\r\nTo: b@example.test\r\nSubject: Hello\r\n\r\nit works\r\n"
        self.run(exe, "sendmail", f"--smtp-addr=127.0.0.1:{port}", "-t", input=message)
        found = json.loads(self.get(web, "/api/v1/messages")[0])
        self.equal("the messages", [m["Subject"] for m in found["messages"]], ["Hello"])
        self.stop()

    # --- PHP ---

    def php(self):
        php, version = self.path("php"), self.build["version"]
        self.env["OPENSSL_CONF"] = str(self.path("openssl_conf"))
        self.env["PHP_INI_SCAN_DIR"] = ""  # not the files of a PHP of the system
        self.env["MIBS"] = ""  # the app sets this: the macOS builds have no MIB files for `snmp`
        self.equal(
            "version",
            self.run(php, "-n", "-r", "echo PHP_MAJOR_VERSION, '.', PHP_MINOR_VERSION, '.', PHP_RELEASE_VERSION;"),
            version,
        )
        self.equal("error text at the start", self.errors, "")
        extensions = self.build["extensions"]
        shared = [e for e in extensions if e["type"] != "builtin"]
        usual = self._ini("usual.ini", [e for e in shared if e["default"]])
        every = self._ini("every.ini", shared)
        for name, ini, wanted in (
            ("usual", usual, [e for e in extensions if e.get("default", True)]),
            ("all", every, extensions),
        ):
            loaded = self.run(php, "-c", ini, "-m").lower().replace("zend opcache", "opcache").split("\n")
            self.equal(f"errors with the {name} extensions", self._start_errors(), "")
            self.equal(f"the {name} extensions", sorted({e["name"] for e in wanted} - set(loaded)), [])
        script = HERE / "data/check.php"
        for ini in (usual, every):
            text = self.run(php, "-c", ini, script)
            self.true("check.php", text.endswith("all good\n"), text + self.errors + self._start_errors())

        port = free_port()
        if self.layout["fpm"]:
            config = self.folder / "fpm.conf"
            config.write_text(
                f"[global]\ndaemonize = no\nerror_log = {self.folder}/fpm.log\n[www]\nlisten = 127.0.0.1:{port}\n"
                "pm = static\npm.max_children = 2\n"
            )
            self.run(self.path("fpm"), "-c", usual, "-y", config, "-t")
            self.start(self.path("fpm"), "-c", usual, "-y", config, "-F", port=port)
        else:
            self.start(self.path("cgi"), "-c", usual, "-b", f"127.0.0.1:{port}", port=port)
        body = fastcgi(port, script)
        self.true("check.php with FastCGI", body.endswith(b"all good\n"), body.decode("utf-8", "replace"))
        self.stop()

    def _ini(self, name, extensions):
        lines = [f'extension_dir = "{posix(self.path("ext_dir"))}"']
        for e in extensions:
            lines.append(
                f'{"zend_extension" if e["type"] == "zend" else "extension"} = "{posix(self.root / e["file"])}"'
            )
        cafile = self.path("cafile") if self.layout["cafile"] else next(p for p in SYSTEM_CA if p.is_file())
        lines += [
            f'openssl.cafile = "{posix(cafile)}"',
            f'curl.cainfo = "{posix(cafile)}"',
            f'error_log = "{posix(self.folder / "php-error.log")}"',
            f'sys_temp_dir = "{posix(self.folder)}"',
            "log_errors = On",
            "display_startup_errors = On",
            "display_errors = On",
            "html_errors = Off",
            "error_reporting = -1",
            "date.timezone = UTC",
            "opcache.enable_cli = 1",
        ]
        path = self.folder / name
        # PHP reads php.ini in the code page of Windows (D-056).
        path.write_text("\n".join(lines) + "\n", "mbcs" if WINDOWS else "utf-8")
        return path

    def _start_errors(self):
        log = self.folder / "php-error.log"
        return log.read_text("utf-8", "replace") if log.is_file() else ""


NGINX_TEMP = ("client_body", "proxy", "fastcgi", "uwsgi", "scgi")
SYSTEM_CA = [
    Path(p) for p in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem")
]


def posix(path):
    return Path(path).as_posix()


def short_path(path):
    """The 8.3 name of a folder on Windows."""
    name = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), name, len(name)):
        raise ctypes.WinError()
    if not name.value.isascii():
        raise SystemExit(f"FAILED: {path} has no 8.3 name")
    return Path(name.value)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fastcgi(port, script):
    """The answer to one request (https://fastcgi-archives.github.io)."""

    def record(kind, content):
        return struct.pack("!BBHHBx", 1, kind, 1, len(content), 0) + content

    params = {
        "SCRIPT_FILENAME": posix(script),
        "REQUEST_METHOD": "GET",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "GATEWAY_INTERFACE": "CGI/1.1",
    }
    pairs = b"".join(
        struct.pack("!BI", len(k), len(v) | 0x80000000) + k.encode() + v.encode() for k, v in params.items()
    )
    with socket.create_connection(("127.0.0.1", port), 60) as s:
        begin = record(1, struct.pack("!HB5x", 1, 0))
        s.sendall(begin + record(4, pairs) + record(4, b"") + record(5, b""))
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    output = b""
    while len(data) >= 8:
        _, kind, _, length, padding = struct.unpack_from("!BBHHB", data)
        if kind == 6:
            output += data[8 : 8 + length]
        data = data[8 + length + padding :]
    return output.partition(b"\r\n\r\n")[2]


if __name__ == "__main__":
    main()
