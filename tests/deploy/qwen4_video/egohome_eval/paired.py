"""Collect baseline and tagged windows once each. See README for the paired experiment."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

from benchmark import MODELS, payload, vision


def collect(output, name, frames, template, offset):
    """Alternate the first variant per window. Only reuse exact completed inputs."""
    if not name or Path(name).name != name or not frames:
        raise ValueError('invalid clip')
    with ThreadPoolExecutor(2) as pool:
        for j, start in enumerate(range(0, len(frames), 48)):
            for tagged in (False, True)[::(-1 if (offset + j) % 2 else 1)]:
                key = 'tag' if tagged else 'base'
                path = output / f'{name}-{start}-{key}.json'
                body = payload(template, frames, start, tagged=tagged)
                digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
                info = dict(clip=name, start=start, end=min(len(frames), start+48),
                            count=len(frames), sha256=digest)
                if path.exists():
                    old = json.loads(path.read_bytes())
                    if (any(old[k] != v for k, v in info.items()) or
                            tuple(a['model'] for a in old['answers']) != MODELS):
                        raise ValueError('changed request or model')
                    continue
                answers = list(pool.map(lambda model: vision(body, model), MODELS))
                tmp = path.with_suffix('.part')
                tmp.write_text(json.dumps(dict(info, answers=answers)))
                tmp.replace(path)
                print(name, start, key, flush=True)


def main():
    import argparse
    import tempfile
    from benchmark import calibration, extract_frames, load_template

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--data', required=True, type=Path)
    parser.add_argument('--template', required=True, type=Path)
    parser.add_argument('--ffmpeg', default='ffmpeg')
    args = parser.parse_args()
    args.output.mkdir(mode=0o700, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        calibration(pool, args.output / 'calibration.json')
    template = load_template(args.template)
    clips = [json.loads(line) for line in (args.data / 'metadata.jsonl').read_text().splitlines()]
    for i, meta in enumerate(sorted(clips, key=lambda m: m['clip_id'], reverse=True)):
        name = meta['clip_id']
        if Path(name).name != name or meta['file_name'] != name + '.mp4':
            raise ValueError('invalid clip name')
        with tempfile.TemporaryDirectory(dir=args.output) as tmp:
            collect(args.output, name, extract_frames(args, meta, tmp), template, i)


if __name__ == '__main__':
    main()
