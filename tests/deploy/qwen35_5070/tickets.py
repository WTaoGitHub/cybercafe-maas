"""Deterministic Chinese service tickets with rule-derived reference answers."""
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

DIGITS = "只输出阿拉伯数字，不要写单位或解释。"


def arithmetic(i, rng):
    if i == 0:
        fixture = Path(__file__).resolve().parents[2] / "maas/fixtures/qwen35_chat/request.json"
        return json.loads(fixture.read_text())["messages"][0]["content"], 128 * 12
    a, b, c = rng.randint(86, 259), rng.randint(11, 49), rng.randint(2, 9)
    if i % 10 == 9:
        a = max(a, c*b + 7)
    tasks = [
        (f"客服月报中共有{a}张工单，每张的平均处理时间是{b}分钟。合计多少分钟？", a*b),
        (f"值班交接时待办{a}单，随后新收到{b}单，另有{c}单从已关闭恢复为待办。没有结单，现有待办多少单？", a+b+c),
        (f"门店有{a}台终端，其中{b}台已完成更新。其余终端每次最多更新{c}台，至少还要几批？", (a-b+c-1)//c),
        (f"工单申请更换{b}个键盘，每个报价{a}元，验收时有{c}个退回不付款。应付多少元？", (b-c)*a),
        (f"故障处理耗时{a}分钟，其中{b}分钟在等配件不收费。其余时间每分钟收{c}元，合计收费多少元？", (a-b)*c),
        (f"会员卡原有{a}分钟，购买{b}小时后又用掉{c}分钟。余额还有多少分钟？", a+60*b-c),
        (f"售后收到{a}单，其中{b}单是重复提交。去重后有{c}单转到其他部门，剩下都要回访。回访多少单？", a-b-c),
        (f"昨日关闭{a}单，今天比昨天多关闭{b}单。两天共关闭多少单？", 2*a+b),
        (f"客服组有{c}人，每人已处理{b}单，另外组内还有{a}单未处理。该组一共收到多少单？", a+c*b),
        (f"仓库原有{a}条网线，{c}家门店各领走{b}条，随后所有门店合计退回{b}条。"
         "当前库存多少条？", a-(c-1)*b),
    ]
    return tasks[i % 10]


def sla(i, rng):
    # Five late and five on time, including one exactly at the limit.
    kind, j = divmod(i, 10)
    delta = [-8, 1, 0, 9, -1, 4, -18, 15, -4, 22][j]
    limit = rng.choice([45, 60, 90, 120])
    start = datetime(2026, 12, 8, 9, rng.randrange(60))
    pause = 0
    rule = "从受理到解决按连续自然时间计时。"
    if kind == 1:
        start = start.replace(hour=23, minute=rng.randint(38, 59))
    if kind == 2:
        pause = rng.randint(10, 35)
        rule = f"从受理到解决计时，其中等待客户回复的{pause}分钟全部扣除。"
    if kind == 3:
        start = start.replace(hour=11, minute=rng.randint(40, 59))
        pause = 60
        rule = "从受理到解决计时，每天12:00到13:00的午休不计入时限。"
    end = start + timedelta(minutes=limit + delta + pause)
    prompt = (f"服务时限复核。{rule}用时超过{limit}分钟才算超时，刚好等于时限算达标。"
              f"受理时间{start:%m月%d日 %H:%M}，解决时间{end:%m月%d日 %H:%M}。"
              "这单是否超时？只输出“达标”或“超时”。")
    return prompt, "超时" if delta > 0 else "达标"


def dispatch(i, rng):
    # (number of affected seats, solution available, payment impact, membership)
    priority, variant = divmod(i, 10)
    seats = [20, 21, 19, 8, 1, 25, 2, 30, 10, 18][variant]
    workaround = bool(rng.randrange(2))
    billing = bool(rng.randrange(2))
    vip = bool(rng.randrange(2))
    if priority == 0:
        seats = 20 + variant
        workaround = False
    else:
        if seats >= 20:
            workaround = True
        billing = priority == 1
        if not billing:
            vip = priority == 2
    issue = ["收银多扣一次，尚未退款", "顾客的充值款已扣但未到账", "结账时订单被重复扣费",
             "顾客押金被扣两次", "充值时钱扣了但余额没变"][variant % 5] if billing else [
             "收银金额无误，打印机卡纸", "充值到账正常，但登录界面卡住", "顾客只是咨询充值优惠，没有扣款",
             "机器反复掉线，账务正常", "耳机无声，未发生扣费"][variant % 5]
    customer = "会员" if vip else "非会员"
    remedy = "已有可用的临时方案" if workaround else "没有可用的临时方案"
    rule = ("按以下顺序派单，首条命中即停止。影响至少20台且没有可用临时方案，派应急组。"
            "发生实际多扣款或扣款未到账，派账务组。会员工单派会员组。其余派常规组。")
    facts = [f"受影响终端共{seats}台", remedy, f"报修人是{customer}", issue]
    rng.shuffle(facts)
    prompt = rule + "本单记录为“" + "，".join(facts) + "”。只输出负责组的完整组名。"
    return prompt, ["应急组", "账务组", "会员组", "常规组"][priority]


def history(i, rng):
    target, other = rng.sample(range(1000, 9999), 2)
    statuses = ["待处理", "处理中", "待回访", "已关闭"]
    chosen = statuses[i % len(statuses)]
    previous = rng.choice([s for s in statuses if s != chosen])
    stamps = sorted(rng.sample(range(8*60, 21*60), 7))
    entries = [(target, "生效", "待处理"), (other, "生效", "处理中"),
               (target, "生效", previous), (target, "生效", chosen),
               (other, "生效", previous), (target, "撤销", previous),
               (other, "生效", "已关闭")]
    lines = [f"{t//60:02}:{t%60:02} 工单{ticket} {flag} 状态改为{state}"
             for t, (ticket, flag, state) in zip(stamps, entries)]
    if i % 3 == 1:
        lines.reverse()
    elif i % 3 == 2:
        rng.shuffle(lines)
    return (f"以下是同一天的变更记录。只看标记为“生效”的记录，忽略撤销项。"
            f"请找出工单{target}按时间最后一次生效的状态，只输出状态名称。\n" + "\n".join(lines)), chosen


def aggregate(i, rng):
    site, other = rng.sample(["东区", "南区", "西区", "北区"], 2)
    m = 2 + i % 4
    rows = [(site, "通过", rng.randint(10, 180)) for _ in range(m)]
    rows += [(site, "驳回", rng.randint(10, 180)), (other, "通过", rng.randint(10, 180)),
             (site, "待审", rng.randint(10, 180)), (other, "驳回", rng.randint(10, 180))]
    rng.shuffle(rows)
    amounts = [v for s, status, v in rows if s == site and status == "通过"]
    question, answer = ("合计退款金额是多少元", sum(amounts)) if i < 20 else (
        "其中最大一笔退款是多少元", max(amounts))
    lines = [f"单号{500+k}，{s}，{status}，{v}元" for k, (s, status, v) in enumerate(rows)]
    return (f"退款工单复核。只统计{site}且审核通过的记录，{question}？\n" + "\n".join(lines)), answer


def chinese():
    rng = random.Random(20261231)
    for task in [arithmetic, sla, dispatch, history, aggregate]:
        for i in range(40):
            prompt, answer = task(i, rng)
            if type(answer) is int and not prompt.endswith(DIGITS):
                prompt += "\n" + DIGITS
            yield f"{task.__name__}-{i:02}", prompt, str(answer)
