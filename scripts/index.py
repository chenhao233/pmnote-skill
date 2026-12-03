"""Refresh, validate and package the public PMNote index (Python standard library)."""
import argparse
import datetime
import json
import importlib.util
from pathlib import Path
import re
import subprocess
import urllib.request
from urllib.parse import urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REFS = ROOT / 'pmnote' / 'references'
spec = importlib.util.spec_from_file_location('public_read', ROOT / 'pmnote/scripts/read.py')
public = importlib.util.module_from_spec(spec)
spec.loader.exec_module(public)
SOURCE = 'https://pmnote.ai/agent-page-index.json'
TITLES = dict(articles='文章与视频配套文字', podcasts='播客公开页面',
              glossary='术语', jobs='公开岗位', services='课程与咨询介绍',
              guides='指南与栏目入口', channels='频道公开目录',
              tools='游戏研发 AI 工具', interviews='面经与公开分享')
HOSTS = {'pmnote.ai', 'www.bilibili.com', 'www.xiaoyuzhoufm.com', 'zhuanlan.zhihu.com'}
CHANNEL_PLATFORMS = {'www.xiaoyuzhoufm.com': '小宇宙',
                     'zhuanlan.zhihu.com': '知乎', 'www.bilibili.com': 'B站'}
LINK = re.compile(r'\]\(([^\s)]+)\)')


def fetch():
    return public.get_json(SOURCE)


def candidate_interview_html(source_index, site_dir, sha):
    built_index = site_dir / 'agent-page-index.json'
    if source_index.resolve() != built_index.resolve():
        raise ValueError('Candidate index must come from the same website build')
    if not re.fullmatch(r'[0-9a-f]{7,40}', sha or ''):
        raise ValueError('Website candidate SHA is required')
    version = json.loads((site_dir / 'h5-version.json').read_text())
    full_sha = version.get('sourceCommit', '')
    if (not re.fullmatch(r'[0-9a-f]{40}', full_sha) or not full_sha.startswith(sha)
            or version.get('sourceDirty') is not False or version.get('profile') != 'web'):
        raise ValueError('Candidate interview archive must come from the clean target website build')
    return (site_dir / 'community/experiences/index.html').read_text()


def snapshot(source_index=None, expected_sha=None, *, site_dir=None, candidate_sha=None):
    html = candidate_interview_html(source_index, site_dir, candidate_sha) if site_dir else None
    before = public.get_json(public.BASE + '/build-info.json')['sha']
    if not re.fullmatch(r'[0-9a-f]{7,40}', before) or (expected_sha and before != expected_sha):
        raise ValueError('Production SHA differs from the release being synchronized')
    data = json.loads(source_index.read_text()) if source_index else fetch()
    data['interviews'] = public.Interviews(candidate_html=html).listing()
    after = public.get_json(public.BASE + '/build-info.json')['sha']
    if before != after:
        raise ValueError('Production changed during Skill snapshot; old files preserved')
    return data, before


def valid_url(url):
    p = urlsplit(url)
    interview = p.netloc == 'pmnote.ai' and p.path == '/community/experiences/' and re.fullmatch(r'entry=[0-9a-f-]{36}', p.fragment)
    if interview:
        public.canonical(p.fragment.removeprefix('entry='))
    if (p.scheme != 'https' or p.netloc not in HOSTS or p.query or (p.fragment and not interview)
            or any(c.isspace() for c in url) or any(c in url for c in '<>()')):
        raise ValueError('Unexpected source URL')
    return p


def verify_interview_detail(sample, detail):
    public.validate_interview(sample)
    public.validate_interview(detail)
    identity = lambda item: (item['id'], item.get('title') or item['originalTitle'], item['sharer'], item['status'])
    if identity(sample) != identity(detail):
        raise ValueError('Interview changed between discovery and body read')
    body = public.interview_markdown(detail)
    if (sample.get('body') or sample.get('sections')) and public.interview_markdown(sample) != body:
        raise ValueError('Interview changed between discovery and body read')
    return body


def render(data, day):
    if data.get('schemaVersion') != 3 or data.get('siteBase') != 'https://pmnote.ai':
        raise ValueError('Unexpected source schema')
    groups = {key: [] for key in TITLES}
    channels = {host: [] for host in CHANNEL_PLATFORMS}
    seen = set()
    for source in ('pages', 'catalog'):
        rows = data.get(source)
        if not isinstance(rows, list) or not rows:
            raise ValueError('Missing source: ' + source)
        for item in rows:
            url, title = item['url'], item['title']
            p = valid_url(url)
            if source == 'pages' and p.netloc != 'pmnote.ai':
                raise ValueError('Non-PMNote page')
            if source == 'catalog' and p.netloc not in CHANNEL_PLATFORMS:
                raise ValueError('Unexpected channel platform')
            if not isinstance(title, str) or not title.strip() or '\n' in title or '\r' in title:
                raise ValueError('Invalid title')
            if url in seen:
                raise ValueError('Duplicate URL')
            seen.add(url)
            path = p.path.rstrip('/')
            key = 'guides'
            if source == 'catalog': key = 'channels'
            elif path.startswith('/articles/') and not path.startswith('/articles/topics/'): key = 'articles'
            elif path.startswith('/podcast/'): key = 'podcasts'
            elif path.startswith('/glossary/'): key = 'glossary'
            elif path.startswith('/job-market/jobs/'): key = 'jobs'
            elif path.startswith('/courses/') or path in ('/services', '/en/services'): key = 'services'
            elif path == '/tools' or (path.startswith('/tools/') and path != '/tools/career-check'): key = 'tools'
            title = title.replace('\\', '\\\\').replace('[', '\\[').replace(']', '\\]').replace('<', '&lt;').replace('>', '&gt;')
            entry = f'- [{title}]({url})'
            groups[key].append(entry)
            if key == 'channels': channels[p.netloc].append(entry)
    thoughts = data.get('thoughts', [])
    if not isinstance(thoughts, list):
        raise ValueError('Invalid work-thought catalog')
    for item in thoughts:
        identity = item.get('id', '')
        if not re.fullmatch(r'thought-[1-9][0-9]*', identity):
            raise ValueError('Invalid thought catalog identity')
        url = item.get('url')
        valid_url(url)
        if url != public.BASE + public.work_path(identity) or url in seen:
            raise ValueError('Duplicate or unexpected thought read URL')
        thought_day = item.get('writtenAt', '')
        if thought_day is None and item.get('dateBasis') == 'unknown':
            pass
        elif not isinstance(thought_day, str) or datetime.date.fromisoformat(thought_day).isoformat() != thought_day:
            raise ValueError('Invalid thought writing day')
        if not isinstance(item.get('title'), str) or not item['title'].strip():
            raise ValueError('Missing thought title')
        seen.add(url)
        groups['articles'].append('- [' + public.thought_title(identity) + '](' + url + ')')
    interviews = data.get('interviews')
    if not isinstance(interviews, list) or not interviews:
        raise ValueError('Missing public interviews; refusing a static-page-only index')
    for item in interviews:
        public.validate_interview(item)
        url = public.canonical(item['id'])
        if url in seen:
            raise ValueError('Duplicate interview URL')
        seen.add(url)
        groups['interviews'].append('- [' + public.label(item.get('title') or item['originalTitle']) + '](' + url + ') · 分享人 @' + public.label(item['sharer']))
    if any(not rows for rows in groups.values()):
        raise ValueError('Empty category; inspect the source before replacing the index')
    result = {key + '.md': '# ' + TITLES[key] + '\n\n' + '\n'.join(rows) + '\n'
              for key, rows in groups.items()}
    result['channels.md'] = '# ' + TITLES['channels'] + '\n\n' + '\n\n'.join(
        '## ' + CHANNEL_PLATFORMS[host] + '\n\n' + '\n'.join(rows)
        for host, rows in channels.items() if rows) + '\n'
    result['interviews.md'] = result['interviews.md'].replace('\n\n', '\n\n目录来自当前匿名公开接口，可能包括面试经历、题单与准备资料；按实际内容引用。链接可在浏览器原位阅读。HTTP只读到加载页时，用随包脚本 `python3 <Skill目录>/scripts/read.py interviews --id <链接中entry的值>` 读取当前公开正文。正文保留分享人署名，不将第三方经历归给Hao；撤下或不可读取时不引用旧缓存。\n\n', 1)
    result['tools.md'] = result['tools.md'].replace('\n\n', '\n\n先按职能与场景找工具，再读详情中的边界、费用和官方来源。可用随包脚本 `python3 <Skill目录>/scripts/read.py tool <工具slug>` 获取官网当前公开正文；价格与能力仍需核对官方来源及日期。\n\n', 1)
    index = ['# PMNote 公开内容索引', '', '更新日期：' + day, '',
             f'数据来源：[PMNote 公开索引]({SOURCE})', '']
    index += [f'- [{TITLES[k]}]({k}.md)：{len(v)} ' + ('条频道内容链接' if k == 'channels' else '个页面')
              for k, v in groups.items()]
    index += ['', '新内容可查阅 [PMNote 当前全站目录](https://pmnote.ai/llms.txt)。', '']
    result['index.md'] = '\n'.join(index)
    return result


def verify_thoughts(data, site_dir=None):
    expected = data.get('thoughts', [])
    if not expected:
        return {'indexed': 0, 'issues': []}  # Current production may predate this capability.
    works = public.Works(site_dir)
    actual = works.listing(topic='work-thoughts')
    if {row['id'] for row in actual} != {row['id'] for row in expected}:
        raise ValueError('Thought discovery differs from the published page catalog')
    evidence = []
    for row in expected:
        payload = works.detail(row['id'])
        work = payload['work']
        thought = work['thought']
        if (work['title'] != row['title'] or (work['date'] or None) != row['writtenAt']
                or (row['writtenAt'] is None and (work.get('dateBasis') != 'unknown' or row.get('dateBasis') != 'unknown'))
                or thought['sourceUrl'] != row['sourceUrl'] or thought['bodyHash'] != row['bodyHash']):
            raise ValueError('Thought body changed between discovery and reading')
        body = public.work_markdown(payload)
        parser = public.ThoughtHtml()
        parser.feed(thought['bodyHtml'])
        parser.close()
        parser.body()
        evidence.append({'id': row['id'], 'url': row['url'], 'writtenAt': work['date'], 'bodyChars': len(body), 'referenceLinks': parser.links, 'bodyHash': thought['bodyHash']})
    return {'indexed': len(evidence), 'issues': evidence}


def check():
    license_body = (ROOT / 'LICENSE').read_bytes()
    if not license_body.decode('utf-8').startswith('PMNote Skill 免费使用许可\n'):
        raise ValueError('Unexpected license')
    if (ROOT / 'pmnote/LICENSE').read_bytes() != license_body:
        raise ValueError('Bundled license differs from repository license')
    assert (ROOT / 'pmnote/SKILL.md').read_text().startswith('---\nname: pmnote\n')
    for p in [*ROOT.glob('*.md'), *ROOT.glob('pmnote/**/*.md')]:
        for link in LINK.findall(p.read_text()):
            if link.startswith('https://'): continue
            if not (p.parent / link.split('#')[0]).resolve().is_file():
                raise ValueError(f'Broken relative link in {p.name}: {link}')
    urls = []
    for key in TITLES:
        urls += LINK.findall((REFS / (key + '.md')).read_text())
    for url in urls: valid_url(url)
    if len(set(urls)) != len(urls): raise ValueError('Duplicate index URL')
    # Check both author and committer; print no private data on failure.
    log = subprocess.check_output(['git', 'log', '--all', '--format=%ae%n%ce'], cwd=ROOT, text=True)
    if any(not line.endswith('@users.noreply.github.com') for line in log.splitlines() if line):
        raise ValueError('Commit history contains a non-noreply email')
    print(f'OK: {len(urls)} unique public links; references, license and commit identities valid')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['update', 'check', 'package', 'impact', 'verify', 'verify-thoughts'])
    parser.add_argument('--remote', action='store_true')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--source-index', type=Path)
    parser.add_argument('--expected-sha')
    parser.add_argument('--site-dir', type=Path)
    parser.add_argument('--candidate-sha')
    args = parser.parse_args()
    if args.command == 'verify-thoughts':
        if not args.source_index or not args.site_dir:
            parser.error('verify-thoughts requires explicit --source-index and --site-dir; no online fallback')
        evidence = verify_thoughts(json.loads(args.source_index.read_text()), args.site_dir)
        print(json.dumps(evidence, ensure_ascii=False))
        return
    if (args.site_dir or args.candidate_sha) and not (args.command == 'impact' and args.source_index and args.site_dir and args.candidate_sha and not args.expected_sha and not args.remote):
        parser.error('Candidate site verification requires impact, --source-index, --site-dir and --candidate-sha')
    if args.source_index and args.command != 'impact':
        parser.error('--source-index is only for candidate impact checks; published indices must come from production')
    if args.command in ('update', 'impact', 'verify') or args.remote:
        day = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
        if (REFS / 'index.md').exists():
            day = re.search(r'更新日期：(\d{4}-\d{2}-\d{2})', (REFS / 'index.md').read_text())[1]
        data, site_sha = snapshot(args.source_index, args.expected_sha, site_dir=args.site_dir, candidate_sha=args.candidate_sha)
        result = render(data, day)
        # An incomplete remote response must not erase an existing category.
        for name, body in result.items():
            old = (REFS / name).read_text() if (REFS / name).exists() else ''
            if name != 'index.md' and body.count('\n- ') < old.count('\n- ') * 0.8:
                raise ValueError(f'Unexpected shrink in {name}; old files left untouched')
        stale = [name for name, body in result.items() if not (REFS / name).exists() or (REFS / name).read_text() != body]
        if args.command == 'impact':
            print(json.dumps({'decision': 'skill_update_required' if stale else 'skill_no_change', 'files': stale, 'productionSha': site_sha, 'candidateIndexVersion': data.get('version')}, ensure_ascii=False))
            return
        if args.command == 'check' or args.command == 'verify':
            if stale: raise ValueError('Refresh needed: ' + ', '.join(stale))
        elif stale:
            day = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
            result = render(data, day)
            for name, body in result.items(): (REFS / name).write_text(body)
            provenance = {'schemaVersion': 1, 'siteSha': site_sha, 'pageIndexVersion': data.get('version'), 'interviews': len(data['interviews']), 'date': day}
            (REFS / 'source.json').write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + '\n')
        if args.command == 'verify':
            sample = next((x for x in data['interviews'] if x.get('company') == '腾讯'), data['interviews'][0])
            detail = public.Interviews().detail(sample['id'])
            body = verify_interview_detail(sample, detail)
            tool = public.tool_text('tripo')
            evidence = {'siteSha': site_sha, 'pageIndexVersion': data.get('version'), 'interviewsIndexed': len(data['interviews']), 'interview': {'title': detail.get('title'), 'url': public.canonical(detail['id']), 'attribution': '分享人 @' + detail['sharer'], 'bodyChars': len(body)}, 'tool': {'url': public.BASE + '/tools/tripo/', 'bodyChars': len(tool)}}
            evidence['thoughts'] = verify_thoughts(data)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n')
            print(json.dumps(evidence, ensure_ascii=False))
    check()
    if args.command == 'package':
        if args.output is None: parser.error('package requires --output')
        paths = [ROOT / 'pmnote/SKILL.md', ROOT / 'pmnote/agents/openai.yaml', ROOT / 'pmnote/LICENSE', ROOT / 'pmnote/scripts/read.py',
                 *[REFS / (key + '.md') for key in TITLES], REFS / 'index.md', REFS / 'course-guide.md', REFS / 'source.json']
        with zipfile.ZipFile(args.output, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in paths: archive.write(path, path.relative_to(ROOT))
        print('Package written:', args.output)


if __name__ == '__main__':
    main()
