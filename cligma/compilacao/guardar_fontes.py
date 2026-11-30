#!/usr/bin/env python3
"""Preserve build inputs and notices; this is not a legal certification.

Run `prepare` before the portable packer and `archive` afterwards. All output
stays outside the Git checkout. Never copies user profiles or authentication.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urljoin, urlparse
from urllib.request import url2pathname
import zipfile

SKIP = {'.git', '.dart_tool', 'target', 'build', '__pycache__', '.idea'}
VERIFIED_ARCHIVES = {
    'windows-x64-release.zip': (
        'ec8cabf36ee4ff24c8d98de25b00e70781eb03876265aee84d0fe554a110036e',
        'Flutter-Engine-LICENSE.txt'),
    'usbmmidd_v2.zip': (
        '629b51e9944762bae73948171c65d09a79595cf4c771a82ebc003fbba5b24f51',
        'TERCEIROS.txt'),
}


def reject_remote_printer(runtime):
    forbidden = [p for p in runtime.rglob('*') if p.name.lower().startswith(
        ('printer_driver_adapter', 'rustdeskprinterdriver'))]
    if forbidden:
        raise RuntimeError('Componente de impressão remota no pacote: ' +
                           ', '.join(str(p.relative_to(runtime)) for p in forbidden))


def run(*args, cwd):
    return subprocess.check_output(args, cwd=cwd).decode('utf-8')


def copy_tree(src, dst):
    shutil.copytree(src, dst, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(*SKIP))


def is_notice(path):
    name = path.name.lower()
    return (name.startswith(('license', 'licence', 'copying', 'notice', 'authors'))
            or name in {'copyright', 'copyright.txt'})


def notices(src, dst, label):
    count = 0
    for current, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in files:
            p = Path(current) / name
            if is_notice(p):
                target = dst / label / p.relative_to(src)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, target)
                count += 1
    return count


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def prepare(root, out):
    reject_remote_printer(root / 'rustdesk')
    if out.exists():
        raise RuntimeError('Use uma pasta de saída nova para cada compilação.')
    out.mkdir(parents=True)
    bundle = out / 'fontes'
    bundle.mkdir()
    # Fail the build if Cargo cannot preserve the versions in its lockfile.
    vendor = bundle / 'vendor-cargo'
    cfg = run('cargo', 'vendor', '--locked', '--versioned-dirs', str(vendor), cwd=root)
    cfg = re.sub(r'(?m)^directory\s*=.*$', 'directory = "../vendor-cargo"', cfg)
    (bundle / 'cargo-vendor-config.toml').write_text(cfg, encoding='utf-8')
    manifest = {'version': '1.0.1', 'legal_certification': False,
                'dart_packages': [], 'external_archives': [],
                'native_source_directories': [], 'review_required': []}
    notice_dir = root / 'rustdesk' / 'licencas'
    notice_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / 'LICENCE', notice_dir / 'GNU-AGPL-3.0.txt')
    copy_tree(root / '_cligma/cligma/licencas', notice_dir / 'suplementares')
    notices(vendor, notice_dir, 'rust')
    flutter_exe = shutil.which('flutter') or shutil.which('flutter.bat')
    if not flutter_exe:
        raise RuntimeError('Flutter não encontrado no PATH.')
    flutter_root = Path(flutter_exe).resolve().parent.parent
    config_file = root / 'flutter/.dart_tool/package_config.json'
    config = json.loads(config_file.read_text(encoding='utf-8'))
    for package in config['packages']:
        uri = config_file.parent.as_uri() + '/'
        parsed = urlparse(urljoin(uri, package['rootUri']))
        if parsed.scheme != 'file':
            raise RuntimeError('URI de pacote não local: ' + package['name'])
        # url2pathname handles file:///C:/ paths on the Windows runner.
        source = Path(url2pathname(parsed.path)).resolve()
        if source == (root / 'flutter').resolve():
            continue
        name = package['name']
        copy_tree(source, bundle / 'vendor-dart' / name)
        n = notices(source, notice_dir, 'dart/' + name)
        inherited = False
        if n == 0 and name in {'flutter_localizations', 'flutter_test', 'flutter_web_plugins'}:
            source.relative_to((flutter_root / 'packages').resolve())
            target = notice_dir / 'dart' / name / 'LICENSE-DO-SDK.txt'
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(flutter_root / 'LICENSE', target)
            shutil.copy2(flutter_root / 'LICENSE', bundle / 'vendor-dart' / name / 'LICENSE-DO-SDK.txt')
            n = 1
            inherited = True
        manifest['dart_packages'].append({'name': name, 'notice_files': n,
                                          'inherited_from_flutter_sdk': inherited})
        if n == 0:
            manifest['review_required'].append('Avisos Dart: ' + name)
    notices(flutter_root, notice_dir, 'flutter-sdk')
    vcpkg = Path(os.environ['VCPKG_ROOT']).resolve()
    share = vcpkg / 'installed/x64-windows-static/share'
    if not share.is_dir():
        raise RuntimeError('Avisos nativos do vcpkg não encontrados: ' + str(share))
    notices(share, notice_dir, 'native')
    copy_tree(share, bundle / 'native/installed-share')
    status = vcpkg / 'installed/vcpkg/status'
    if status.exists():
        shutil.copy2(status, bundle / 'native/status')
    for source in sorted((vcpkg / 'buildtrees').glob('*/src')):
        copy_tree(source, bundle / 'native/buildtrees' / source.parent.name / 'src')
        manifest['native_source_directories'].append(source.parent.name)
    downloads = vcpkg / 'downloads'
    if downloads.exists():
        dest = bundle / 'native/downloads'
        dest.mkdir(parents=True)
        for source in downloads.iterdir():
            if source.is_file():
                shutil.copy2(source, dest / source.name)
    # Exact recipe revisions, including local overlay ports, accompany sources.
    native_recipes = bundle / 'native/vcpkg-recipes'
    for rel in run('git', 'ls-files', '-z', cwd=vcpkg).split('\0'):
        source = vcpkg / rel
        if rel and source.is_file():
            target = native_recipes / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    manifest['vcpkg_commit'] = run('git', 'rev-parse', 'HEAD', cwd=vcpkg).strip()
    for name, (expected_hash, license_file) in VERIFIED_ARCHIVES.items():
        source = root / name
        if not source.is_file():
            raise RuntimeError('Arquivo externo utilizado não foi preservado: ' + name)
        if source.is_file():
            if sha256(source) != expected_hash:
                raise RuntimeError('O binário externo mudou; revisar antes de distribuir: ' + name)
            target = bundle / 'external-archives' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            record = {'name': name, 'sha256': sha256(source), 'bytes': source.stat().st_size}
            record['license_notice'] = 'licencas/suplementares/' + license_file
            manifest['external_archives'].append(record)
            # Read original notices without executing anything in the archives.
            with zipfile.ZipFile(source) as archive:
                for item in archive.infolist():
                    path = Path(item.filename.replace('\\', '/'))
                    if not item.is_dir() and is_notice(path):
                        if '..' in path.parts or path.is_absolute():
                            raise RuntimeError('Caminho inseguro no arquivo externo.')
                        target = notice_dir / 'externos' / name / path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(archive.read(item))
    manifest['remote_printing'] = {'included': False, 'runtime_package_checked': True}
    if not manifest['native_source_directories']:
        manifest['review_required'].append(
            'Cache nativo sem árvores-fonte: obter fontes indicados pelas receitas vcpkg.')
    (notice_dir / 'LEIA-ME.txt').write_text(
        'Suporte Cligma 1.0.1 — versão modificada do RustDesk em 29/11/2026.\n'
        'O aplicativo é distribuído sob a GNU AGPL v3.\n'
        'Cada componente de terceiros conserva sua licença e seus créditos.\n'
        'Fontes gratuitos desta versão:\n'
        'https://github.com/igoranicheli-lab/cligma-suporte/releases/tag/cligma-v1.0.1\n',
        encoding='utf-8')
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                                       encoding='utf-8')


def archive(root, out):
    reject_remote_printer(root / 'rustdesk')
    manifest_file = out / 'manifest.json'
    manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
    bundle = out / 'fontes'
    tree = bundle / 'SuporteCligma-fonte'
    for rel in run('git', 'ls-files', '-z', '--recurse-submodules', cwd=root).split('\0'):
        source = root / rel
        if rel and source.is_file():
            target = tree / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    # Include generated integration and the new source added by the Cligma patch.
    for pattern in ['src/bridge_generated*.rs', 'flutter/lib/generated_bridge*.dart',
                    'flutter/*/Runner/bridge_generated.h', 'src/cligma_server.rs']:
        for source in root.glob(pattern):
            target = tree / source.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    copy_tree(root / '_cligma/cligma', tree / 'cligma')
    shutil.copy2(root / 'Cargo.lock', tree / 'Cargo.lock')
    shutil.copy2(root / 'flutter/pubspec.lock', tree / 'flutter/pubspec.lock')
    shutil.copy2(root / '_cligma_recipe/.github/workflows/cligma-windows.yml',
                 tree / 'COMPILACAO-CLIGMA.yml')
    copy_tree(root / 'rustdesk/licencas', bundle / 'licencas')
    manifest['upstream_commit'] = run('git', 'rev-parse', 'HEAD', cwd=root).strip()
    manifest['personalization_commit'] = run('git', 'rev-parse', 'HEAD', cwd=root / '_cligma').strip()
    manifest['submodules'] = run('git', 'submodule', 'status', '--recursive', cwd=root).strip()
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    shutil.copy2(manifest_file, bundle / 'manifest.json')
    (bundle / 'LEIA-ME-FONTES.txt').write_text(
        'FONTES DA COMPILAÇÃO DO SUPORTE CLIGMA 1.0.1\n\n'
        'SuporteCligma-fonte/ contém os fontes efetivamente utilizados, incluindo a integração gerada.\n'
        'COMPILACAO-CLIGMA.yml registra a receita; cligma/ contém as alterações e a rotina de coleta.\n'
        'vendor-cargo/ e vendor-dart/ preservam os pacotes obtidos durante a compilação.\n'
        'Para usar o vendor Cargo, mescle cargo-vendor-config.toml em '
        'SuporteCligma-fonte/.cargo/config.toml, preservando as opções existentes.\n'
        'Os pacotes Dart são guardados por nome. Seus arquivos pubspec.yaml identificam versões; '
        'o lockfile da aplicação registra o grafo resolvido. A receita padrão usa flutter pub get.\n'
        'native/ guarda receitas, avisos, arquivos baixados e árvores-fonte nativas disponíveis; '
        'cache de binários pode tornar essa coleta parcial.\n'
        'external-archives/ preserva os binários externos originais; não os apresenta como fontes.\n'
        'manifest.json relaciona evidências e itens review_required ainda sujeitos a conferência.\n'
        'A presença deste arquivo não certifica conformidade jurídica.\n', encoding='utf-8')
    # No token, profile, .git directory, build cache or complete environment dump.
    zip_path = out / 'Suporte_Cligma_1.0.1_Fontes_e_Dependencias.zip'
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive_file:
        for source in sorted(bundle.rglob('*')):
            if source.is_file():
                archive_file.write(source, source.relative_to(bundle))
    evidence = {'version': '1.0.1', 'github_run_id': os.environ.get('GITHUB_RUN_ID'),
                'files': [], 'review_required': manifest['review_required'],
                'legal_certification': False}
    for source in [zip_path, root / 'SignOutput/Grupo-Cligma-Suporte-Remoto.exe']:
        evidence['files'].append({'name': source.name, 'sha256': sha256(source),
                                  'bytes': source.stat().st_size})
    (out / 'VERIFICACAO-DA-COMPILACAO.json').write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Fontes e hashes gerados. A revisão dos itens review_required é necessária antes de publicar.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['prepare', 'archive'])
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    root, out = args.root.resolve(), args.out.resolve()
    if out == root or root in out.parents:
        raise SystemExit('A saída deve ficar fora do checkout para evitar recursão.')
    {'prepare': prepare, 'archive': archive}[args.command](root, out)
