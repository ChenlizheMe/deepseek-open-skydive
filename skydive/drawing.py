"""A tiny declarative language. The model can describe a scene, never run Python here."""

import ast
from dataclasses import dataclass
from math import isfinite

from .skins import HEX

PALETTE = {
    "amber": "#F4C169",
    "ice": "#99D3F2",
    "coral": "#FF795E",
    "mint": "#91DFC1",
    "white": "#FFFFFD",
    "ink": "#202127",
    "blue": "#347EF5",
    "red": "#ED4C4F",
    "paper": "#EAEBED",
}

GUIDE = """draw 是在当前画面上透明叠加一组图形，不会修改下面的文件。只用下列绘图语句，每行一次调用。
坐标为画面千分比整数，卡片定位左上角，圆半径按短边千分比。最多 36 条。最后一个颜色参数可选，默认主题色，也使用 #RRGGBB 或 'amber','ice','coral','mint','white','ink','blue','red','paper'。优先直接在画面留白上用无底色 text 和细线标注；深色背景用 white，浅色用 ink。仅需要示意图时在留白处用 sheet(x,y,宽,高) 铺浅色纸，叠加深色图形，所有坐标仍相对整屏。卡片只用于摘要。
ring(520,430,40)
rect(230,110,300,150)
ellipse(190,320,110,200)
highlight(450,300,240,110)
polygon([(150,360),(300,290),(370,410)],'#137EAD')
curve(90,550,150,180,300,800,380,370)
arrow(240,200,450,430,'ice')
line(80,240,660,240)
path([(100,400),(260,310),(350,430)],'mint')
label(180,220,'点击这里')
text(50,220,19,'实际字号为像素','white')
sheet(300,230,300,350,'paper')
disk(450,400,78,'#0B5E8A')
ticks(450,400,78,12,'ink')
checklist(40,600,['已检查','需要确认'],1,'white')
card(50,250,'摘要',['第一点','第二点'])
bars(500,270,'对比',['本周','上周'],[42,35])
trend(60,320,'趋势',[3,8,4,9])
score(300,120,'甲',1,'乙',0)
用 clear 清空。绘图可配合口述要求更换颜色、位置或大小。不要包含敏感信息或凭空编造数据。"""


class DrawingError(ValueError):
    pass


def small_text(value):
    return isinstance(value, str) and 0 < len(value) <= 72 and value.isprintable()


def coordinate(value):
    return type(value) is int and 0 <= value <= 1000


def point(value):
    return isinstance(value, (tuple, list)) and len(value) == 2 and all(map(coordinate, value))


def values(value):
    return (
        isinstance(value, list)
        and 1 <= len(value) <= 12
        and all(
            type(number) in (int, float) and abs(number) <= 1e8 and isfinite(number)
            for number in value
        )
    )


def lines(value):
    return isinstance(value, list) and 1 <= len(value) <= 6 and all(map(small_text, value))


def points(value):
    return isinstance(value, list) and 2 <= len(value) <= 80 and all(map(point, value))


XY = (coordinate, coordinate)
SYNTAX = {
    "arrow": XY + XY,
    "line": XY + XY,
    "curve": XY * 4,
    "rect": XY * 2,
    "ellipse": XY * 2,
    "highlight": XY * 2,
    "polygon": (lambda v: points(v) and len(v) >= 3,),
    "path": (points,),
    "ring": XY + (lambda value: coordinate(value) and 2 <= value <= 500,),
    "label": XY + (small_text,),
    "text": XY + (lambda n: coordinate(n) and 11 <= n <= 72, small_text),
    "sheet": XY + XY,
    "disk": XY + (lambda n: coordinate(n) and 1 <= n <= 500,),
    "ticks": XY + (coordinate, lambda n: coordinate(n) and 2 <= n <= 60),
    "checklist": XY + (lines, coordinate),
    "card": XY + (small_text, lines),
    "bars": XY + (small_text, lines, values),
    "trend": XY + (small_text, values),
    "score": XY + (small_text, coordinate, small_text, coordinate),
}


@dataclass(frozen=True)
class Shape:
    name: str
    args: tuple
    color: str | None


def parse_call(node):
    if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
        raise DrawingError("每行只能有一个绘图调用")
    call = node.value
    if not isinstance(call.func, ast.Name) or call.func.id not in SYNTAX or call.keywords:
        raise DrawingError("未知的绘图指令")
    name = call.func.id
    checks = SYNTAX[name]
    args = [ast.literal_eval(arg) for arg in call.args]
    color = None
    if len(args) == len(checks) + 1:
        color = args.pop()
        if not isinstance(color, str) or (color not in PALETTE and not HEX.fullmatch(color)):
            raise DrawingError("未知的颜色")
    if len(args) != len(checks) or not all(check(v) for check, v in zip(checks, args)):
        raise DrawingError("绘图参数超出范围")
    if name == "checklist" and args[3] > len(args[2]):
        raise DrawingError("完成项超过列表长度")
    if name == "bars" and (len(args[3]) != len(args[4]) or min(args[4]) < 0):
        raise DrawingError("条形图需要等量标签和非负数值")
    if name == "trend" and len(args[3]) < 2:
        raise DrawingError("折线图至少需要两个点")
    return Shape(name, tuple(args), color)


def parse_scene(source):
    if not isinstance(source, str) or not 0 < len(source) <= 3500:
        raise DrawingError("绘图脚本应为 1 至 3500 字符")
    try:
        tree = ast.parse(source.strip())
        if not 1 <= len(tree.body) <= 36:
            raise DrawingError("每帧应包含 1 至 36 个图形")
        if len({node.lineno for node in tree.body}) != len(tree.body):
            raise DrawingError("每行只能有一个绘图调用")
        return tuple(parse_call(node) for node in tree.body)
    except DrawingError:
        raise
    except (SyntaxError, TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise DrawingError("仅支持绘图语句及字面量参数") from exc


EXAMPLE = """text(78,104,21,'方位指示器','white')
sheet(78,190,260,450,'paper')
ring(208,415,166,'ink')
ticks(208,415,166,36,'ink')
line(208,415,273,270,'#0B5E8A')
line(208,415,172,490,'ink')
disk(208,415,10,'ink')
label(201,323,'N','ink')
checklist(78,695,['刻度每 10° 一格','强调指北方向','调整指针长度'],2,'white')
arrow(526,485,310,405)
bars(558,180,'信号强度',['接收','发送'],[86,52])
trend(558,480,'高度变化',[120,160,152,230,242,308,339])
"""
