# -*- coding: utf-8 -*-
"""OpenPets 本地工具：天气查询（Open-Meteo）+ 统一工具执行入口。

两种对话后端共用：
- API Key 模式：把 TOOL_SCHEMAS 交给 Qwen function calling，由 execute_tool 执行；
- Headless 模式：不直接调用这里（agent 用自己的工具），但可复用天气查询逻辑测试。
"""
from __future__ import print_function

import json

try:
    import requests
except Exception:  # pragma: no cover - requirements.txt 已包含 requests
    requests = None

DEFAULT_TIMEOUT = 10.0

TOOL_PROMPT_HINT = (
    "你可以先调用工具查询实时信息再回答。当前可用工具：get_weather（查询城市当前天气）。"
    "如果工具查询失败或没有结果，就直接说明没查到，再按已有知识简短回答，不要编造实时数据。"
)

WEATHER_CODE_TEXT = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "大毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "小阵雨",
    81: "中阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "强阵雪",
    95: "雷暴",
    96: "雷暴伴小冰雹",
    99: "雷暴伴大冰雹",
}

WEATHER_PARAMETERS = {
    "type": "object",
    "properties": {
        "city": {
            "type": "string",
            "description": "城市名，中文或英文均可，例如 北京、上海、Tokyo",
        }
    },
    "required": ["city"],
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": (
                "查询指定城市当前天气：天气状况、气温、体感温度、湿度、风速和今日最高/最低温。"
                "用户问天气时先调用本工具；查询失败再按已有知识回答。"
            ),
            "parameters": WEATHER_PARAMETERS,
        },
    }
]


def _http_get_json(url, params=None, timeout=DEFAULT_TIMEOUT):
    """GET JSON；默认走环境代理，代理不可用时自动直连重试一次。"""
    if requests is None:
        raise RuntimeError("缺少 requests 依赖")
    try:
        response = requests.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except Exception as first_exc:
        session = requests.Session()
        session.trust_env = False
        try:
            response = session.get(url, params=params, timeout=timeout)
            response.raise_for_status()
            return response.json()
        except Exception:
            raise RuntimeError("网络请求失败：%s" % first_exc)


def _format_value(value, digits=1):
    if value is None:
        return "未知"
    try:
        number = float(value)
    except Exception:
        return str(value)
    text = ("%." + str(digits) + "f") % number
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text + "°C"


def _weather_text(code):
    try:
        code_int = int(code)
    except Exception:
        return "未知天气"
    return WEATHER_CODE_TEXT.get(code_int, "天气代码 %s" % code_int)


def query_weather(city, timeout=DEFAULT_TIMEOUT):
    """查询城市天气，返回 (ok, text)。任何失败都返回可读中文原因。"""
    city = str(city or "").strip()
    if not city:
        return False, "天气查询失败：没有提供城市名。"
    if len(city) > 60:
        city = city[:60]
    try:
        geo = _http_get_json(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "zh", "format": "json"},
            timeout=timeout,
        )
        results = (geo or {}).get("results") or []
        if not results:
            return False, "天气查询失败：找不到城市「%s」。" % city
        place = results[0] or {}
        latitude = place.get("latitude")
        longitude = place.get("longitude")
        if latitude is None or longitude is None:
            return False, "天气查询失败：城市「%s」缺少坐标。" % city
        forecast = _http_get_json(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": latitude,
                "longitude": longitude,
                "current": ("temperature_2m,relative_humidity_2m,"
                            "apparent_temperature,weather_code,wind_speed_10m"),
                "daily": "temperature_2m_max,temperature_2m_min,weather_code",
                "timezone": "auto",
                "forecast_days": 1,
            },
            timeout=timeout,
        )
    except Exception as exc:
        return False, "天气查询失败：%s" % exc

    current = (forecast or {}).get("current") or {}
    daily = (forecast or {}).get("daily") or {}
    name = str(place.get("name") or city)
    region = " ".join(str(x) for x in (place.get("country"), place.get("admin1"))
                      if x and str(x) != name)
    label = "%s（%s）" % (name, region) if region else name

    parts = ["当前%s" % _weather_text(current.get("weather_code"))]
    if current.get("temperature_2m") is not None:
        temp = _format_value(current.get("temperature_2m"))
        feels = _format_value(current.get("apparent_temperature"))
        parts.append("气温 %s（体感 %s）" % (temp, feels))
    if current.get("relative_humidity_2m") is not None:
        parts.append("湿度 %s%%" % current.get("relative_humidity_2m"))
    if current.get("wind_speed_10m") is not None:
        parts.append("风速 %s km/h" % current.get("wind_speed_10m"))
    high = (daily.get("temperature_2m_max") or [None])[0]
    low = (daily.get("temperature_2m_min") or [None])[0]
    if high is not None or low is not None:
        day_code = (daily.get("weather_code") or [None])[0]
        parts.append("今日 %s~%s，%s" % (
            _format_value(low), _format_value(high), _weather_text(day_code)))
    if current.get("time"):
        parts.append("观测时间 %s" % current.get("time"))
    return True, "%s：%s。" % (label, "，".join(parts))


def execute_tool(name, arguments=None):
    """执行本地工具，始终返回给模型看的文本（失败也返回原因）。"""
    name = str(name or "").strip()
    args = arguments if isinstance(arguments, dict) else {}
    if name in ("get_weather", "weather"):
        city = (args.get("city") or args.get("location")
                or args.get("query") or "")
        ok, text = query_weather(city)
        if not ok:
            return text + " 请如实告诉用户没查到实时天气，可按常识给一般性建议。"
        return text
    return "未知工具：%s" % (name or "(空)")


def tool_names():
    return [item["function"]["name"] for item in TOOL_SCHEMAS]
