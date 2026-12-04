"""Direct mTLS link: one network TCP connection per CloudBench HTTP connection."""

import argparse
import asyncio
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
from time import monotonic
from contextlib import suppress

IDENTITY = "lium-bench"
CLOUD_PORT = 28118
POD_PORT = 8443


def issue(directory):
    """Create separate client/server bundles. Never copy the whole directory."""
    os.umask(0o077)
    directory.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        ca = Path(scratch)

        def openssl(*args):
            subprocess.run(["openssl", *map(str, args)], check=True,
                           stdout=subprocess.DEVNULL)

        key, cert = ca / "ca.key", ca / "ca.pem"
        openssl("req", "-x509", "-newkey", "ed25519", "-nodes", "-days", "2",
                "-subj", "/CN=CloudBench ephemeral link CA",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                "-keyout", key, "-out", cert)
        for role, cn, eku in (("pod", IDENTITY, "serverAuth"),
                              ("cloud", "cloudbench", "clientAuth")):
            dest = directory / role
            dest.mkdir(mode=0o700)
            request, extensions = ca / (role + ".csr"), ca / (role + ".ext")
            extensions.write_text(
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                f"extendedKeyUsage={eku}\nsubjectAltName=DNS:{cn}\n", encoding="ascii"
            )
            openssl("req", "-new", "-newkey", "ed25519", "-nodes",
                    "-subj", f"/CN={cn}", "-keyout", dest / "peer.key", "-out", request)
            openssl("x509", "-req", "-in", request, "-CA", cert, "-CAkey", key,
                    "-CAcreateserial", "-extfile", extensions, "-days", "2",
                    "-out", dest / "peer.pem")
            shutil.copyfile(cert, dest / "ca.pem")


def tls(role, directory):
    purpose = ssl.Purpose.SERVER_AUTH if role == "cloud" else ssl.Purpose.CLIENT_AUTH
    context = ssl.create_default_context(purpose, cafile=str(directory / "ca.pem"))
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(directory / "peer.pem", directory / "peer.key")
    return context


async def copy_stream(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()


async def close(writer):
    writer.close()
    with suppress(OSError, asyncio.TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), 2)


async def listener(role, tls_dir, port, upstream, pod_loopback=False):
    context = tls(role, tls_dir)

    async def handle(reader, writer):
        other = None
        started = monotonic()
        try:
            kwargs = (dict(ssl=context, server_hostname=IDENTITY, ssl_handshake_timeout=8)
                      if role == "cloud" else {})
            source, other = await asyncio.wait_for(asyncio.open_connection(*upstream, **kwargs), 10)
            pumps = (asyncio.create_task(copy_stream(reader, other)),
                     asyncio.create_task(copy_stream(source, writer)))
            try:
                await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for pump in pumps:
                    pump.cancel()
                await asyncio.gather(*pumps, return_exceptions=True)
        except (OSError, asyncio.TimeoutError) as e:
            print(f"{role}: upstream connect failed after {monotonic() - started:.3f}s: {type(e).__name__} {e}", flush=True)
        finally:
            writers = (writer, other) if other else (writer,)
            await asyncio.gather(*(close(w) for w in writers))

    host = "0.0.0.0" if role == "pod" and not pod_loopback else "127.0.0.1"
    kwargs = dict(ssl=context, ssl_handshake_timeout=8) if role == "pod" else {}
    return await asyncio.start_server(handle, host, port, **kwargs)


async def run(args, upstream):
    async with await listener(args.mode, args.tls_dir, args.listen_port, upstream) as server:
        print(f"{args.mode}: listening on {server.sockets[0].getsockname()}", flush=True)
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    init = commands.add_parser("init")
    init.add_argument("directory", type=Path)
    pod = commands.add_parser("pod")
    pod.add_argument("tls_dir", type=Path)
    pod.add_argument("--listen-port", type=int, default=POD_PORT)
    pod.add_argument("--backend-port", type=int, default=8000)
    cloud = commands.add_parser("cloud")
    cloud.add_argument("tls_dir", type=Path)
    cloud.add_argument("lium_ip")
    cloud.add_argument("lium_public_port", type=int)
    cloud.add_argument("--listen-port", type=int, default=CLOUD_PORT)
    args = parser.parse_args()
    if args.mode == "init":
        issue(args.directory)
    else:
        upstream = (("127.0.0.1", args.backend_port) if args.mode == "pod"
                    else (args.lium_ip, args.lium_public_port))
        try:
            asyncio.run(run(args, upstream))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
