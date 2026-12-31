"""Check the reference answers independently from the rendered tickets."""
import math
import re
import unittest
from datetime import datetime

from accuracy import extraction, score
from tickets import chinese


class TicketTest(unittest.TestCase):
    def test_copy(self):
        items = list(extraction())
        self.assertEqual(len(items), 32)
        for _, prompt, expected in items:
            lines = [s[5:] for s in prompt.splitlines() if s.startswith("ITEM ")]
            self.assertEqual(" ".join(lines), expected)

    def test_zh(self):
        items = list(chinese())
        self.assertEqual(len(items), 200)
        self.assertEqual(len({p for _, p, _ in items}), 200)
        for ident, prompt, expected in items:
            kind, number = ident.split("-")
            with self.subTest(case=ident):
                actual = getattr(self, kind)(prompt, int(number))
                self.assertEqual(str(actual), expected)

    def arithmetic(self, text, i):
        numbers = list(map(int, re.findall(r"\d+", text)))
        if i % 10 == 0:
            return math.prod(numbers[-2:])
        if i % 10 == 7:
            x, y = numbers
            return x + (x + y)
        if i % 10 == 9:
            x, y, z, returned = numbers
            return x - sum([z] * y) + returned
        x, y, z = numbers
        return {
            1: x+y+z, 2: math.ceil((x-y)/z), 3: x*y-y*z,
            4: x*z-y*z, 5: x-z+y*60, 6: x-(y+z),
            8: sum([y]*x)+z,
        }[i % 10]

    def sla(self, text, i):
        start, end = [datetime.strptime(x, "%m月%d日 %H:%M") for x in
                      re.findall(r"\d+月\d+日 \d+:\d+", text)]
        minutes = (end-start).total_seconds()/60
        pause = re.search(r"等待客户回复的(\d+)分钟", text)
        if pause:
            minutes -= int(pause[1])
        if "午休" in text:
            self.assertLess(start.hour, 12)
            self.assertGreaterEqual(end.hour, 13)
            minutes -= 60
        limit = int(re.search(r"超过(\d+)分钟", text)[1])
        return "达标" if minutes <= limit else "超时"

    def dispatch(self, text, i):
        facts = text.split("本单记录为")[1]
        if int(re.search(r"共(\d+)台", facts)[1]) >= 20 and "没有可用" in facts:
            return "应急组"
        if re.search("多扣一次|未到账|重复扣费|被扣两次|余额没变", facts):
            return "账务组"
        return "常规组" if "非会员" in facts else "会员组"

    def history(self, text, i):
        ticket = re.search(r"工单(\d+)", text)[1]
        valid = re.findall(r"(\d+:\d+) 工单" + ticket + r" 生效 状态改为(\S+)", text)
        return max(valid)[1]

    def aggregate(self, text, i):
        site = re.search("统计(..)且", text)[1]
        amounts = [int(v) for v in re.findall(site + r"，通过，(\d+)元", text)]
        return max(amounts) if "最大" in text else sum(amounts)

    def test_score(self):
        self.assertEqual(score("a b", "a\nb", "stop"), "correct")
        self.assertEqual(score("42", "42", "length"), "truncated")
        self.assertEqual(score("42", "42元", "stop"), "wrong")
        self.assertEqual(score("42", "", "stop"), "empty")


if __name__ == "__main__":
    unittest.main()
