"""
PB 전문 투자 대시보드 v2 - 세련된 Private Banking 스타일 리디자인
실행: streamlit run pb_dashboard_v2.py
필요 패키지: streamlit, FinanceDataReader, yfinance, plotly, pandas, numpy, pykrx
"""
import datetime
import html as _html
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, wait as _futures_wait

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import plotly.io as pio
from plotly.subplots import make_subplots
import streamlit as st

try:
    import FinanceDataReader as fdr
except Exception:
    fdr = None
try:
    import yfinance as yf
except Exception:
    yf = None
try:
    import requests
except Exception:
    requests = None
# pykrx는 import만으로도 무겁고, 탭8에서만 쓴다. 앱 시작 시 불러오지 않고
# 탭8에서 필요할 때만 지연 import한다(첫 로딩 단축).
krx_stock = None

# 서버(Streamlit Cloud)는 UTC라 datetime.now()를 그대로 쓰면 조회 시각이
# 한국 시간보다 9시간 이르게 표시된다. 화면에 보이는 시각·기준일은 전부 KST.
KST = datetime.timezone(datetime.timedelta(hours=9))

def now_kst():
    return datetime.datetime.now(KST)

def now_kst_str():
    return now_kst().strftime("%Y-%m-%d %H:%M")

def kst_today():
    return now_kst().date()

# --- 지표 기준일 표시 (2026-12-13 사용자 지시) ---
# 실시간이 아니라 전일 종가/당일 결정값 기준임을 값 옆에 작게 적는다.
# 날짜는 데이터 소스가 준 실제 마지막 관측일만 쓰고, 모르면 "기준일 미상"으로
# 둔다(조회 시각을 기준일인 것처럼 쓰지 않는다).
def _asof_date(value):
    """Timestamp/date/문자열 -> date. 해석 불가·결측이면 None."""
    try:
        if value is None:
            return None
        ts = pd.Timestamp(value)
        if pd.isna(ts):
            return None
        return ts.date()
    except Exception:
        return None

def asof_short(value):
    """기준일 짧은 표기 '12/11'. 모르면 '—'."""
    d = _asof_date(value)
    return f"{d.month}/{d.day}" if d else "—"

def asof_label(value, kind="종가", today=None):
    """기준일 라벨: 과거면 '12/11 종가 기준', 오늘이면 '오늘 12/12 당일 값 기준'.
    오늘 값은 장중이면 종가 확정 전일 수 있어 '종가'라고 단정하지 않는다.
    kind='결정값'이면 FRED 금리처럼 발표값인 지표용 표기가 된다."""
    d = _asof_date(value)
    if d is None:
        return "기준일 미상"
    today = _asof_date(today) or kst_today()
    if d == today:
        return f"오늘 {d.month}/{d.day} 당일 값 기준"
    if d > today:
        return f"{d.month}/{d.day} 기준"
    return f"{d.month}/{d.day} {kind} 기준"

def series_asof(series):
    """시리즈의 마지막 유효 관측 시점. 없으면 None."""
    try:
        s = pd.Series(series).dropna()
        return s.index[-1] if len(s) else None
    except Exception:
        return None

def frame_asof_label(df, kind="종가"):
    """열별 마지막 관측일이 다를 수 있는 표의 기준일 범위 라벨.
    예: '자산별 12/10~12/12 종가 기준'. 전부 같으면 단일 라벨."""
    dates = []
    if df is not None and not df.empty:
        for col in df.columns:
            d = _asof_date(series_asof(df[col]))
            if d:
                dates.append(d)
    if not dates:
        return "기준일 미상"
    lo, hi = min(dates), max(dates)
    if lo == hi:
        return asof_label(hi, kind)
    return f"자산별 {lo.month}/{lo.day}~{hi.month}/{hi.day} {kind} 기준"

def series_range_label(series, kind="종가"):
    """계산 구간 라벨: '2023-12-12 ~ 12/11 종가 기준'."""
    try:
        s = pd.Series(series).dropna()
    except Exception:
        return "기준일 미상"
    if s.empty:
        return "기준일 미상"
    return f"{_asof_date(s.index[0])} ~ {asof_label(s.index[-1], kind)}"

def relative_strength_pct(series, benchmark, periods=21):
    """벤치마크 대비 상대수익률(%): (종목 수익률+1)/(벤치마크 수익률+1)-1.
    공통 거래일만 사용하고, 데이터가 부족하면 NaN(가짜 값 만들지 않음)."""
    try:
        joined = pd.concat([series, benchmark], axis=1, join="inner").dropna()
        if len(joined) <= periods:
            return float("nan")
        s_ret = float(joined.iloc[-1, 0] / joined.iloc[-1 - periods, 0])
        b_ret = float(joined.iloc[-1, 1] / joined.iloc[-1 - periods, 1])
        if b_ret == 0:
            return float("nan")
        return (s_ret / b_ret - 1) * 100
    except Exception:
        return float("nan")

# ============================================================
# 0. 페이지 / 테마 설정
# ============================================================
st.set_page_config(
    page_title="PB 전문 투자 대시보드",
    page_icon="◆",
    layout="wide",
    initial_sidebar_state="auto",  # 모바일에서는 사이드바 자동 접힘
)

# 팔레트: 딥 네이비 + 웜 골드 + 틸 (PB / 프라이빗뱅킹 무드)
NAVY = "#0F2043"
NAVY2 = "#1B3468"
GOLD = "#C5A880"
TEAL = "#0E7C7B"
SLATE = "#5B6472"
BG = "#F6F7F9"
CARD = "#FFFFFF"
UP = "#C0392B"    # 한국 시장 관례: 상승 = 빨강
DOWN = "#2456A6"  # 하락 = 파랑
PALETTE = ["#0F2043", "#C5A880", "#0E7C7B", "#7A8BA6", "#B7794C", "#4C6FFF", "#8E7CC3", "#5B6472"]

pio.templates["pb"] = go.layout.Template(
    layout=go.Layout(
        font=dict(family="Pretendard, 'Noto Sans KR', sans-serif", color="#1E2430", size=12),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        colorway=PALETTE,
        xaxis=dict(gridcolor="#E6E8EC", linecolor="#D5D8DE", zerolinecolor="#E6E8EC", showgrid=True),
        yaxis=dict(gridcolor="#E6E8EC", linecolor="#D5D8DE", zerolinecolor="#E6E8EC", showgrid=True),
        # 범례는 차트 아래에 둔다 — 제목/차트와 겹치는 문제 방지
        legend=dict(bgcolor="rgba(0,0,0,0)", orientation="h", y=-0.16, x=0,
                    font=dict(size=11), tracegroupgap=6),
        hovermode="x unified",
        margin=dict(l=54, r=18, t=56, b=78),
    )
)
pio.templates.default = "pb"

st.markdown(
    """
    <style>
    .stApp { background: #F6F7F9; }
    [data-testid="stSidebar"] { background: #0F2043; }
    [data-testid="stSidebar"] * { color: #EDEFF3 !important; }
    [data-testid="stSidebar"] .stSelectbox div, [data-testid="stSidebar"] input { color:#1E2430 !important; }
    .hero {
        background: linear-gradient(120deg, #0F2043 0%, #1B3468 62%, #274B8F 100%);
        border-radius: 16px; padding: 26px 30px 22px; margin-bottom: 18px;
        border-bottom: 3px solid #C5A880;
    }
    .hero h1 { color:#FFFFFF; font-size: 30px; margin:0 0 6px; letter-spacing:-0.5px; font-weight:700;}
    .hero p  { color:#C9D2E0; font-size: 14px; margin:0; }
    .hero .gold { color:#C5A880; }
    [data-testid="stMetric"] {
        background:#FFFFFF; border:1px solid #E6E8EC; border-radius:12px;
        padding:12px 14px; box-shadow:0 1px 3px rgba(15,32,67,.05);
    }
    [data-testid="stMetricLabel"] { color:#5B6472; font-size:12px; }
    [data-testid="stMetricValue"] { color:#0F2043; font-size:21px; }
    .stTabs [data-baseweb="tab-list"] { gap:6px; }
    .stTabs [data-baseweb="tab"] {
        background:#FFFFFF; border:1px solid #E6E8EC; border-radius:10px 10px 0 0; padding:8px 14px;
    }
    .stTabs [aria-selected="true"] { background:#0F2043 !important; color:#FFFFFF !important; }
    .insight {
        background:#FFFFFF; border-left:4px solid #C5A880; border-radius:8px;
        padding:14px 16px; border-top:1px solid #E6E8EC; border-right:1px solid #E6E8EC; border-bottom:1px solid #E6E8EC;
        font-size:14px; line-height:1.7; color:#1E2430;
    }
    .section-note { color:#5B6472; font-size:13px; margin-top:-6px; line-height:1.6; word-break:keep-all; }
    /* --- 데일리 카드형 개편 (2026-12-23 사용자 스크린샷 방향) --- */
    .mkt-grid { display:grid; gap:10px; margin:6px 0 12px; }
    .mkt-grid-primary { grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); }
    .mkt-grid-sub { grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); }
    .mkt-grid-mcap { grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); }
    .mkt-card { border-radius:14px; padding:14px 16px; min-height:92px;
        box-sizing:border-box; word-break:keep-all; overflow-wrap:anywhere; }
    .mkt-card .lab { font-size:13px; opacity:.92; margin-bottom:4px; }
    .mkt-card .val { font-size:24px; font-weight:800; line-height:1.2; letter-spacing:-.5px; }
    .mkt-card .chg { font-size:13.5px; font-weight:700; margin-top:3px; }
    .mkt-card .asof { font-size:11px; opacity:.75; margin-top:5px; }
    .mkt-card.up { background:linear-gradient(135deg,#D7263D,#B71C2E); color:#FFFFFF; }
    .mkt-card.down { background:linear-gradient(135deg,#2563C9,#1B4FA3); color:#FFFFFF; }
    .mkt-card.flat { background:#E8EBF0; color:#1E2430; }
    .mkt-card.failed { background:#FFFFFF; border:1px dashed #C3CAD4; color:#5B6472; }
    .mkt-card.light { background:#FFFFFF; border:1px solid #E6E8EC; color:#1E2430;
        box-shadow:0 1px 3px rgba(15,32,67,.05); min-height:84px; }
    .mkt-card.light .lab { color:#5B6472; }
    .mkt-card.light .val { font-size:20px; color:#0F2043; }
    .mkt-card .chg.up { color:#D7263D; } .mkt-card .chg.down { color:#2563C9; }
    .mkt-card.up .chg, .mkt-card.down .chg { color:#FFFFFF; }
    .mcap-card .lab { font-weight:700; color:#1E2430; font-size:14px; }
    .mcap-card .sub { font-size:11px; color:#8A93A3; white-space:nowrap;
        overflow:hidden; text-overflow:ellipsis; }
    .mcap-card .val { font-size:17px; }
    .etf-bars { display:grid; grid-template-columns:1fr 1fr; gap:4px 28px;
        background:#FFFFFF; border:1px solid #E6E8EC; border-radius:14px;
        padding:14px 18px; margin:6px 0 12px; }
    .etf-row { display:grid; grid-template-columns:minmax(104px,1.2fr) 1fr 58px;
        align-items:center; gap:10px; padding:3px 0; font-size:13px; }
    .etf-row .nm { color:#1E2430; word-break:keep-all; }
    .etf-row .nm .tk { color:#8A93A3; font-size:11.5px; }
    .etf-track { background:#EEF0F4; border-radius:5px; height:12px; position:relative; }
    .etf-fill { position:absolute; top:0; bottom:0; border-radius:5px; }
    .etf-fill.up { background:#D7263D; } .etf-fill.down { background:#2563C9; }
    .etf-row .pc { text-align:right; font-weight:700; }
    .etf-row .pc.up { color:#D7263D; } .etf-row .pc.down { color:#2563C9; }
    .etf-row .pc.failed { color:#8A93A3; font-weight:400; }
    @media (max-width: 768px) {
        .mkt-grid-primary { grid-template-columns:repeat(2,1fr); }
        .mkt-grid-sub, .mkt-grid-mcap { grid-template-columns:repeat(2,1fr); }
        .mkt-card { padding:11px 12px; min-height:80px; }
        .mkt-card .val { font-size:19px; }
        .mkt-card.light .val { font-size:17px; }
        .etf-bars { grid-template-columns:1fr; padding:10px 12px; }
        .etf-row { grid-template-columns:minmax(92px,1.1fr) 1fr 54px; font-size:12.5px; }
    }
    hr { border-color:#E6E8EC; }
    /* --- 시인성: 글자 겹침/줄바꿈 방지 --- */
    .block-container { padding-top:1.2rem; padding-bottom:2.5rem; }
    h1, h2, h3, h4 { word-break:keep-all; line-height:1.35 !important; }
    [data-testid="stMetric"] { min-height:86px; }
    [data-testid="stMetricLabel"] p { white-space:normal !important; line-height:1.35; word-break:keep-all; }
    [data-testid="stMetricValue"] { white-space:normal !important; overflow-wrap:anywhere; line-height:1.25; }
    [data-testid="stMetricDelta"] { white-space:normal !important; line-height:1.3; }
    .stTabs [data-baseweb="tab-list"] { flex-wrap:wrap; row-gap:6px; }
    .stTabs [data-baseweb="tab"] p { white-space:normal; word-break:keep-all; line-height:1.3; }
    [data-testid="stDataFrame"] { font-size:13px; }
    .insight { word-break:keep-all; overflow-wrap:anywhere; margin-bottom:10px; }
    @media (max-width: 768px) {
        .hero { padding:18px 18px 16px; }
        .hero h1 { font-size:21px; }
        .hero p { font-size:12.5px; line-height:1.55; }
        [data-testid="stMetricValue"] { font-size:16px; }
        [data-testid="stMetric"] { min-height:74px; padding:9px 10px; }
        /* 휴대폰: 좌우 여백 축소, 지표 카드·차트 열이 2열→줄바꿈으로 쌓이게 */
        .block-container { padding-left:0.8rem; padding-right:0.8rem; padding-top:0.8rem; }
        [data-testid="stHorizontalBlock"] { flex-wrap:wrap; }
        [data-testid="stHorizontalBlock"] > [data-testid="column"] {
            min-width:calc(50% - 0.5rem); flex:1 1 calc(50% - 0.5rem);
        }
        .stTabs [data-baseweb="tab"] { padding:6px 8px; }
        [data-testid="stDataFrame"] { font-size:12px; }
        .insight { font-size:13px; padding:11px 12px; }
        .section-note { font-size:12.5px; }
        /* 탭 10개가 줄바꿈으로 화면을 먹지 않게 한 줄 가로 스크롤로 */
        .stTabs [data-baseweb="tab-list"] {
            flex-wrap:nowrap; overflow-x:auto; overflow-y:hidden;
            -webkit-overflow-scrolling:touch; padding-bottom:4px;
        }
        .stTabs [data-baseweb="tab"] { flex:0 0 auto; }
        .stTabs [data-baseweb="tab"] p { white-space:nowrap; }
        /* 차트·표·입력·버튼이 든 열은 한 줄 전체 폭으로 쌓는다.
           예전 규칙은 [1,4] 레이아웃도 50/50으로 눌러 차트가 반쪽이 됐다.
           지표 카드 열만 2열(위 규칙)을 유지한다. */
        [data-testid="stHorizontalBlock"] > [data-testid="column"]:has(
            [data-testid="stPlotlyChart"], [data-testid="stDataFrame"],
            [data-testid="stSelectbox"], [data-testid="stMultiSelect"],
            [data-testid="stRadio"], [data-testid="stSlider"],
            [data-testid="stTextInput"], [data-testid="stDateInput"],
            [data-testid="stButton"], [data-testid="stDownloadButton"]) {
            min-width:100%; flex:1 1 100%;
        }
        /* 터치 대상 최소 높이와 iOS 입력 확대 방지 */
        .stButton > button, .stDownloadButton > button { min-height:44px; }
        [data-testid="stExpander"] summary { min-height:44px; }
        [data-testid="stChatInput"] textarea,
        [data-testid="stTextInput"] input { font-size:16px; }
        [data-testid="stChatMessage"] { padding:10px 12px; font-size:14px; }
    }
    </style>
    <div class="hero">
      <h1>◆ PB 전문 투자 대시보드 <span class="gold">— Private View</span></h1>
      <p>기술적 분석 · 글로벌 매크로 비교 · 밸류에이션 · 포트폴리오 · 배당 · 퀀트 스크리너 · 파생 관제 · ETF 수급 · 데일리 브리핑 · 추천종목 · 덕칠이 챗봇</p>
    </div>
    """,
    unsafe_allow_html=True,
)

# --- 로그 스케일 토글 (2026-12-14 사용자 지시: 모든 차트에 버튼) ---
# 양수 값만 있는 축에만 적용한다. 음수·0이 섞인 차트(수익률·상관·기여도·
# 수급점수·낙폭 등)는 로그 축이 불가능하거나 왜곡되므로 토글 대신 사유를
# 캡션으로 적는다. 사이드바 전역 토글을 바꾸면 차트별 토글이 전부 따라가고,
# 그 뒤에는 차트별로 따로 켜고 끌 수 있다.
LOG_TOGGLE_KEYS = [
    "t1_price_log", "t2_multi_log", "t2_abs_log", "t3_price_log",
    "t3_scatter_log", "t4_cum_log", "t4_frontier_log", "t5_price_log",
    "t7_index_log", "t8_etf_log",
    # 전략 백테스트(추천종목 탭 5개)·연금 ETF 백테스트(데일리 3개) 토글
    "t_picks_bt_0_log", "t_picks_bt_1_log", "t_picks_bt_2_log",
    "t_picks_bt_3_log", "t_picks_bt_4_log",
    "t9_etf_bt_0_log", "t9_etf_bt_1_log", "t9_etf_bt_2_log",
]

def log_scale_eligible(values):
    """값이 전부 양수일 때만 True. NaN·무한대는 무시하고, 빈 입력은 False."""
    try:
        arr = np.asarray(list(values), dtype=float)
    except (TypeError, ValueError):
        return False
    arr = arr[np.isfinite(arr)]
    return len(arr) > 0 and bool((arr > 0).all())

def apply_log_scale(fig, axis="y", rows=None, secondary_ys=None):
    """fig의 지정 축을 로그 스케일로 바꾼다. rows/secondary_ys로 부분 적용 가능."""
    update = fig.update_yaxes if axis == "y" else fig.update_xaxes
    if rows is None and secondary_ys is None:
        update(type="log")
    else:
        for row in (rows or [None]):
            for sec in (secondary_ys or [None]):
                kwargs = {"type": "log"}
                if row is not None:
                    kwargs["row"] = row
                    kwargs["col"] = 1
                if sec is not None:
                    kwargs["secondary_y"] = sec
                update(**kwargs)
    return fig

def log_toggle(key, label="📐 로그 스케일 (Y축)", disabled=False):
    """차트 바로 위에 붙는 로그 토글 버튼. 기본값은 사이드바 전역 설정."""
    help_txt = "같은 비율의 움직임이 같은 높이로 보이는 로그 축입니다. 양수 값인 축에만 적용됩니다."
    if key in st.session_state:
        return st.toggle(label, key=key, disabled=disabled, help=help_txt)
    return st.toggle(label, value=False, key=key, disabled=disabled, help=help_txt)

with st.sidebar:
    st.markdown("### ⚙️ 차트 공통 설정")
    freq_option = st.selectbox("데이터 주기", ["일봉", "주봉", "월봉", "연봉"], index=0)
    use_log_scale = st.checkbox("로그 스케일 (모든 양수 차트)", value=False)
    st.caption("이 스위치를 바꾸면 각 차트 위의 로그 토글이 전부 따라갑니다. "
               "차트별로 따로 켜고 끌 수도 있습니다. 음수·0이 섞인 차트"
               "(수익률·상관·낙폭 등)는 로그 축이 불가능해 사유를 캡션으로 적었습니다.")
    if st.session_state.get("_log_global_prev") != use_log_scale:
        for _lk in LOG_TOGGLE_KEYS:
            st.session_state[_lk] = use_log_scale
        st.session_state["_log_global_prev"] = use_log_scale
    st.markdown("---")
    st.caption("데이터: Yahoo Finance · FinanceDataReader(FRED/KRX) · pykrx · "
               "네이버 금융(한국 종목·해외주식 재무 폴백)")
    st.caption("색상 관례: 상승 빨강 / 하락 파랑 (국내 기준)")
    st.caption("지표 옆 작은 글씨는 기준일입니다 — 실시간이 아니라 전일 종가/당일 결정값 기준입니다.")
freq_map = {"일봉": "D", "주봉": "W", "월봉": "ME", "연봉": "YE"}
resample_freq = freq_map[freq_option]

# ============================================================
# 1. 유니버스 / 사전
# ============================================================
# 추천·스크리너 공용 유니버스 스냅샷 (2026-12-17 장중 조회).
# 국내: 네이버 금융 시총 순위에서 코스피+코스닥 통합, 보통주만
#   (우선주·ETF·ETN·스팩 제외, 리츠·인프라 상장증권 포함) 상위 100.
# 해외: Nasdaq screener 시총 순위에서 미국 상장 보통주·ADR만
#   (우선주·스팩·ETF·채권성 증권·분할예탁증권 제외, 동일 회사
#   복수 클래스는 GOOGL·BRK-B 하나만) 상위 100. ADR 포함이라
#   SK하이닉스 ADR(SKHY)처럼 국내 종목과 겹칠 수 있다.
# 스냅샷이라 시총 순위가 바뀌면 갱신이 필요하다(화면 캡션 명시).
# 2026-12-17 야후 일괄 조회로 전 종목 가격 히스토리를 확인했다.
# ANT(Anthropic)는 상장 직후라 히스토리가 짧아(18거래일) 데이터
# 부족으로 추천·백테스트 초기 구간에서 제외될 수 있다.
UNIVERSE_SNAPSHOT_DATE = "2026-12-17"
US_TOP100_SNAPSHOT = [  # (티커, 회사명) 시총 내림차순
    ("AAPL", "Apple Inc."), ("GOOGL", "Alphabet Inc."),
    ("MSFT", "Microsoft Corporation"), ("NVDA", "NVIDIA Corporation"),
    ("AMZN", "Amazon.com Inc."), ("SPCX", "Space Exploration Technologies Corp."),
    ("ANT", "Anthropic PBC"), ("META", "Meta Platforms Inc."),
    ("AVGO", "Broadcom Inc."), ("TSM", "Taiwan Semiconductor Manufacturing Company Ltd."),
    ("TSLA", "Tesla Inc."), ("LLY", "Eli Lilly and Company"),
    ("BRK-B", "Berkshire Hathaway Inc."), ("WMT", "Walmart Inc."),
    ("SKHY", "SK hynix Inc."), ("MU", "Micron Technology Inc."),
    ("JPM", "JP Morgan Chase & Co."), ("V", "Visa Inc."),
    ("AMD", "Advanced Micro Devices Inc."), ("JNJ", "Johnson & Johnson"),
    ("XOM", "ExxonMobil Holdings Corporation"), ("MA", "Mastercard Incorporated"),
    ("ABBV", "AbbVie Inc."), ("ASML", "ASML Holding N.V."),
    ("CSCO", "Cisco Systems Inc."), ("COST", "Costco Wholesale Corporation"),
    ("PLTR", "Palantir Technologies Inc."), ("KO", "Coca-Cola Company (The)"),
    ("PG", "Procter & Gamble Company (The)"), ("CVX", "Chevron Corporation"),
    ("PANW", "Palo Alto Networks Inc."), ("GE", "GE Aerospace"),
    ("MRK", "Merck & Company Inc."), ("HD", "Home Depot Inc. (The)"),
    ("ORCL", "Oracle Corporation"), ("BAC", "Bank of America Corporation"),
    ("UNH", "UnitedHealth Group Incorporated"), ("NVS", "Novartis AG"),
    ("PM", "Philip Morris International Inc"), ("AZN", "AstraZeneca PLC"),
    ("INTC", "Intel Corporation"), ("TM", "Toyota Motor Corporation"),
    ("RTX", "RTX Corporation"), ("HSBC", "HSBC Holdings plc."),
    ("SHEL", "Shell PLC"), ("IBM", "International Business Machines Corporation"),
    ("AMGN", "Amgen Inc."), ("MS", "Morgan Stanley"),
    ("RY", "Royal Bank Of Canada"), ("TMO", "Thermo Fisher Scientific Inc"),
    ("CAT", "Caterpillar Inc."), ("ANET", "Arista Networks Inc."),
    ("NFLX", "Netflix Inc."), ("SAP", "SAP SE"),
    ("CRWD", "CrowdStrike Holdings Inc."), ("TXN", "Texas Instruments Incorporated"),
    ("AMAT", "Applied Materials Inc."), ("LIN", "Linde plc"),
    ("GS", "Goldman Sachs Group Inc. (The)"), ("DIS", "Walt Disney Company (The)"),
    ("WFC", "Wells Fargo & Company"), ("SHOP", "Shopify Inc."),
    ("LRCX", "Lam Research Corporation"), ("MUFG", "Mitsubishi UFJ Financial Group Inc."),
    ("BABA", "Alibaba Group Holding Limited"), ("MCD", "McDonald's Corporation"),
    ("VZ", "Verizon Communications Inc."), ("AXP", "American Express Company"),
    ("GILD", "Gilead Sciences Inc."), ("PEP", "PepsiCo Inc."),
    ("KOF", "Coca Cola Femsa S.A.B. de C.V."), ("GEV", "GE Vernova Inc."),
    ("DELL", "Dell Technologies Inc."), ("WELL", "Welltower Inc."),
    ("BHP", "BHP Group Limited"), ("ABT", "Abbott Laboratories"),
    ("NVO", "Novo Nordisk A/S"), ("APH", "Amphenol Corporation"),
    ("WMB", "Williams Companies Inc. (The)"), ("KLAC", "KLA Corporation"),
    ("TTE", "TotalEnergies SE"), ("C", "Citigroup Inc."),
    ("TD", "Toronto Dominion Bank (The)"), ("ARM", "Arm Holdings plc"),
    ("UNP", "Union Pacific Corporation"), ("NEE", "NextEra Energy Inc."),
    ("DE", "Deere & Company"), ("TMUS", "T-Mobile US Inc."),
    ("BLK", "BlackRock Inc."), ("DHR", "Danaher Corporation"),
    ("QCOM", "QUALCOMM Incorporated"), ("ADI", "Analog Devices Inc."),
    ("SAN", "Banco Santander S.A."), ("SCHW", "Charles Schwab Corporation (The)"),
    ("ACN", "Accenture plc Class A Ordinary Shares (Ireland)"), ("BUD", "Anheuser-Busch Inbev SA"),
    ("PFE", "Pfizer Inc."), ("T", "AT&T Inc."),
    ("TJX", "TJX Companies Inc. (The)"), ("SONY", "Sony Group Corporation"),
]
KR_TOP100_SNAPSHOT = [  # (종목명, 종목코드, 시장) 시총 내림차순
    ("삼성전자", "005930", "KOSPI"), ("SK하이닉스", "000660", "KOSPI"),
    ("SK스퀘어", "402340", "KOSPI"), ("LG에너지솔루션", "373220", "KOSPI"),
    ("삼성전기", "009150", "KOSPI"), ("삼성바이오로직스", "207940", "KOSPI"),
    ("현대차", "005380", "KOSPI"), ("삼성생명", "032830", "KOSPI"),
    ("셀트리온", "068270", "KOSPI"), ("KB금융", "105560", "KOSPI"),
    ("삼성물산", "028260", "KOSPI"), ("SK", "034730", "KOSPI"),
    ("신한지주", "055550", "KOSPI"), ("삼성SDI", "006400", "KOSPI"),
    ("기아", "000270", "KOSPI"), ("현대모비스", "012330", "KOSPI"),
    ("한화에어로스페이스", "012450", "KOSPI"), ("두산에너빌리티", "034020", "KOSPI"),
    ("하나금융지주", "086790", "KOSPI"), ("HD현대중공업", "329180", "KOSPI"),
    ("LG전자", "066570", "KOSPI"), ("삼성화재", "000810", "KOSPI"),
    ("NAVER", "035420", "KOSPI"), ("LS ELECTRIC", "010120", "KOSPI"),
    ("삼성에스디에스", "018260", "KOSPI"), ("HMM", "011200", "KOSPI"),
    ("POSCO홀딩스", "005490", "KOSPI"), ("우리금융지주", "316140", "KOSPI"),
    ("효성중공업", "298040", "KOSPI"), ("메리츠금융지주", "138040", "KOSPI"),
    ("고려아연", "010130", "KOSPI"), ("HD현대일렉트릭", "267260", "KOSPI"),
    ("LG화학", "051910", "KOSPI"), ("한국전력", "015760", "KOSPI"),
    ("HD한국조선해양", "009540", "KOSPI"), ("한미반도체", "042700", "KOSPI"),
    ("KT&G", "033780", "KOSPI"), ("포스코퓨처엠", "003670", "KOSPI"),
    ("현대글로비스", "086280", "KOSPI"), ("한화오션", "042660", "KOSPI"),
    ("SK텔레콤", "017670", "KOSPI"), ("LG", "003550", "KOSPI"),
    ("SK이노베이션", "096770", "KOSPI"), ("기업은행", "024110", "KOSPI"),
    ("삼성중공업", "010140", "KOSPI"), ("삼성E&A", "028050", "KOSPI"),
    ("미래에셋증권", "006800", "KOSPI"), ("카카오", "035720", "KOSPI"),
    ("한화시스템", "272210", "KOSPI"), ("알테오젠", "196170", "KOSDAQ"),
    ("HD현대", "267250", "KOSPI"), ("현대오토에버", "307950", "KOSPI"),
    ("KT", "030200", "KOSPI"), ("한진칼", "180640", "KOSPI"),
    ("에이피알", "278470", "KOSPI"), ("대한항공", "003490", "KOSPI"),
    ("DB손해보험", "005830", "KOSPI"), ("레인보우로보틱스", "277810", "KOSDAQ"),
    ("에코프로비엠", "247540", "KOSDAQ"), ("S-Oil", "010950", "KOSPI"),
    ("카카오뱅크", "323410", "KOSPI"), ("에코프로", "086520", "KOSDAQ"),
    ("한국항공우주", "047810", "KOSPI"), ("LG씨엔에스", "064400", "KOSPI"),
    ("크래프톤", "259960", "KOSPI"), ("HD현대마린솔루션", "443060", "KOSPI"),
    ("삼양식품", "003230", "KOSPI"), ("삼성에피스홀딩스", "0126Z0", "KOSPI"),
    ("두산", "000150", "KOSPI"), ("NH투자증권", "005940", "KOSPI"),
    ("LIG디펜스앤에어로스페이스", "079550", "KOSPI"), ("포스코인터내셔널", "047050", "KOSPI"),
    ("현대건설", "000720", "KOSPI"), ("아모레퍼시픽", "090430", "KOSPI"),
    ("한국타이어앤테크놀로지", "161390", "KOSPI"), ("LG이노텍", "011070", "KOSPI"),
    ("한국금융지주", "071050", "KOSPI"), ("하이브", "352820", "KOSPI"),
    ("현대로템", "064350", "KOSPI"), ("주성엔지니어링", "036930", "KOSDAQ"),
    ("가온전선", "000500", "KOSPI"), ("LS", "006260", "KOSPI"),
    ("코웨이", "021240", "KOSPI"), ("삼성증권", "016360", "KOSPI"),
    ("SK바이오팜", "326030", "KOSPI"), ("GS", "078930", "KOSPI"),
    ("LG유플러스", "032640", "KOSPI"), ("키움증권", "039490", "KOSPI"),
    ("한미약품", "128940", "KOSPI"), ("이수페타시스", "007660", "KOSPI"),
    ("유한양행", "000100", "KOSPI"), ("한화솔루션", "009830", "KOSPI"),
    ("한화", "000880", "KOSPI"), ("삼성카드", "029780", "KOSPI"),
    ("삼천당제약", "000250", "KOSDAQ"), ("오리온", "271560", "KOSPI"),
    ("대우건설", "047040", "KOSPI"), ("카카오페이", "377300", "KOSPI"),
    ("맥쿼리인프라", "088980", "KOSPI"), ("두산밥캣", "241560", "KOSPI"),
]
TOP_US_100 = [t for t, _ in US_TOP100_SNAPSHOT]
# GS(골드만삭스 티커 vs 국내 GS)처럼 이름이
# 겹치면 가격·수급 딕셔너리 키가 충돌하므로 국내 종목을 구분해 표기한다.
TOP_KR_100_NAMES = [f"{n}(국내)" if n in set(TOP_US_100) else n
                    for n, _, _ in KR_TOP100_SNAPSHOT]
US_COMPANY_NAME = dict(US_TOP100_SNAPSHOT)
KR_TOP100_TICKER = {disp: f"{c}.KS" if m == "KOSPI" else f"{c}.KQ"
                    for disp, (_, c, m) in zip(TOP_KR_100_NAMES,
                                               KR_TOP100_SNAPSHOT)}

def universe_basis_caption() -> str:
    """추천 유니버스 구성 근거 한 줄 (데일리·챗봇·스냅샷 공용)."""
    return (f"유니버스: 국내 코스피+코스닥 통합 보통주 시총 상위 100종목"
            f"(네이버 금융 시총 순위) + 해외 미국 상장 보통주·ADR 시총 "
            f"상위 100종목(Nasdaq screener), {UNIVERSE_SNAPSHOT_DATE} "
            "장중 조회 스냅샷 기준. 우선주·ETF·ETN·스팩·채권성 증권은 "
            "제외했고(리츠·인프라 상장증권은 포함), 동일 회사 복수 "
            "클래스는 하나만 넣었습니다. ADR이 포함돼 국내 종목과 "
            "겹치는 종목(SK하이닉스 ADR 등)이 있을 수 있고, 이름이 "
            "겹치는 GS는 국내 종목을 GS(국내)로 구분합니다. "
            "스냅샷이라 시총 순위가 바뀌면 갱신이 필요합니다.")

# ============================================================
# 반월 시점(point-in-time) 백테스트 모집단 (2026-12-28 개편)
# 모집단은 매월 월중(15일)·월말 시총 상위 국내 100 + 해외(미국
# 상장, ADR 포함) 100으로 반월마다 교체한다. 선정일에는 그날
# 이전 가장 최근 스냅샷만 쓴다(미래 정보 사용 금지). 연말
# 스냅샷만으로 1년을 적용하던 이전 방식은 연중 새로 강해진
# 기업이 다음 연말까지 진입 못 하고 약해진 기업이 계속 남는
# 문제가 있어 반월 갱신으로 바꿨다. 스냅샷 원본은
# pit_semi_monthly_universe.csv(2015-12~2026-11, 264개).
# 국내 원천: KRX 정보데이터시스템 전종목 시세(MDCSTAT01501)
#   스냅샷일 이하 마지막 거래일, 코스피+코스닥 보통주(우선주·
#   스팩 제외, 리츠·인프라 포함) 시총 상위 100. 12월말
#   스냅샷은 기존 연말 모집단(PIT_KR_MEMBERS)과 전 연도 일치.
# 해외 원천: CompaniesMarketCap 종목별 시총 시리즈(2015~2019
#   월별, 2020년 이후 주별 포인트 중 스냅샷일 이하 최근 값,
#   45일 이상 오래된 포인트는 제외). 후보 풀은 기존 연말
#   모집단 합집합 + CMC 현재 시총 상위 미국 상장 + S&P500
#   역대 구성종목이라, 풀에 없던 종목의 월중 진입은 놓칠 수
#   있다. CMC에 페이지가 없는 피인수 4종목(CELG·RAI·TWX·구
#   FOXA)은 보존 가격×연말 주식수로 시총을 복원해 넣었다.
#   FMX·KOF는 CMC 시총이 수년간 약 5배 과대해 제외했다.
# 상장폐지·피인수 종목 가격은 야후에 없어 별도 파일로 보존한다:
#   pit_kr_delisted_prices.csv (KRX 원본, 네이버 수정주가 비율로
#   자본변동 조정), pit_us_delisted_prices.csv (Sina Finance,
#   미조정 원주가에서 RAI 2:1 분할만 조정, 구 FOXA는 FOX 프록시).
#   합병 대가(현금·주식교환·CVR)는 마지막 종가 이후 반영되지 않는다.
PIT_SNAPSHOT_META = {  # 연말: (기준일, 국내 100위 시총(원), 해외 100위 시총(달러))
    2015: ("2015-12-30", 2249871120000, 60163300000),
    2016: ("2016-12-29", 2017120381000, 64882600000),
    2017: ("2017-12-28", 2772640000000, 81711400000),
    2018: ("2018-12-28", 2588427562500, 70351500000),
    2019: ("2019-12-30", 2308300000000, 85280000000),
    2020: ("2020-12-30", 3030762873600, 99529900000),
    2021: ("2021-12-30", 3510912481850, 119452500000),
    2022: ("2022-12-29", 2908710127170, 102982500000),
    2023: ("2023-12-28", 3430867798800, 112065700000),
    2024: ("2024-12-30", 3416629785000, 122002600000),
    2025: ("2025-12-30", 5231135781400, 146505800000),
}
PIT_KR_MEMBERS = {  # 연말: [(종목코드, 당시 종목명, 당시 시장)] 시총 내림차순
    2015: [("005930","삼성전자","KOSPI"), ("005380","현대차","KOSPI"), ("015760","한국전력","KOSPI"), ("028260","삼성물산","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("012330","현대모비스","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("032830","삼성생명","KOSPI"), ("051910","LG화학","KOSPI"), ("035420","NAVER","KOSPI"), ("000270","기아차","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("055550","신한지주","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("034730","SK","KOSPI"), ("051900","LG생활건강","KOSPI"), ("000810","삼성화재","KOSPI"), ("005490","POSCO","KOSPI"), ("033780","KT&G","KOSPI"), ("105560","KB금융","KOSPI"), ("003550","LG","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("002790","아모레G","KOSPI"), ("068270","셀트리온","KOSDAQ"), ("010950","S-Oil","KOSPI"), ("010130","고려아연","KOSPI"), ("066570","LG전자","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("035250","강원랜드","KOSPI"), ("006400","삼성SDI","KOSPI"), ("047810","한국항공우주","KOSPI"), ("128940","한미약품","KOSPI"), ("008930","한미사이언스","KOSPI"), ("030200","KT","KOSPI"), ("023530","롯데쇼핑","KOSPI"), ("001040","CJ","KOSPI"), ("086280","현대글로비스","KOSPI"), ("086790","하나금융지주","KOSPI"), ("001800","오리온","KOSPI"), ("035720","카카오","KOSDAQ"), ("024110","기업은행","KOSPI"), ("009540","현대중공업","KOSPI"), ("004020","현대제철","KOSPI"), ("021240","코웨이","KOSPI"), ("088350","한화생명","KOSPI"), ("000030","우리은행","KOSPI"), ("161390","한국타이어","KOSPI"), ("018880","한온시스템","KOSPI"), ("009240","한샘","KOSPI"), ("139480","이마트","KOSPI"), ("005830","동부화재","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("078930","GS","KOSPI"), ("009150","삼성전기","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("032640","LG유플러스","KOSPI"), ("002380","KCC","KOSPI"), ("009830","한화케미칼","KOSPI"), ("000120","CJ대한통운","KOSPI"), ("027410","BGF리테일","KOSPI"), ("007310","오뚜기","KOSPI"), ("007070","GS리테일","KOSPI"), ("004800","효성","KOSPI"), ("051600","한전KPS","KOSPI"), ("012750","에스원","KOSPI"), ("029780","삼성카드","KOSPI"), ("036460","한국가스공사","KOSPI"), ("004990","롯데제과","KOSPI"), ("001450","현대해상","KOSPI"), ("016360","삼성증권","KOSPI"), ("000720","현대건설","KOSPI"), ("130960","CJ E&M","KOSDAQ"), ("026960","동서","KOSDAQ"), ("006800","대우증권","KOSPI"), ("011210","현대위아","KOSPI"), ("000100","유한양행","KOSPI"), ("008770","호텔신라","KOSPI"), ("069960","현대백화점","KOSPI"), ("000880","한화","KOSPI"), ("012630","현대산업","KOSPI"), ("086900","메디톡스","KOSDAQ"), ("005940","NH투자증권","KOSPI"), ("071050","한국금융지주","KOSPI"), ("005300","롯데칠성","KOSPI"), ("004370","농심","KOSPI"), ("079160","CJ CGV","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("084990","바이로메드","KOSDAQ"), ("010140","삼성중공업","KOSPI"), ("037620","미래에셋증권","KOSPI"), ("005440","현대그린푸드","KOSPI"), ("005610","삼립식품","KOSPI"), ("030000","제일기획","KOSPI"), ("000210","대림산업","KOSPI"), ("011070","LG이노텍","KOSPI"), ("047040","대우건설","KOSPI"), ("079550","LIG넥스원","KOSPI"), ("004170","신세계","KOSPI"), ("192400","쿠쿠전자","KOSPI")],
    2016: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("005380","현대차","KOSPI"), ("015760","한국전력","KOSPI"), ("012330","현대모비스","KOSPI"), ("035420","NAVER","KOSPI"), ("028260","삼성물산","KOSPI"), ("032830","삼성생명","KOSPI"), ("005490","POSCO","KOSPI"), ("055550","신한지주","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("105560","KB금융","KOSPI"), ("051910","LG화학","KOSPI"), ("034730","SK","KOSPI"), ("000270","기아차","KOSPI"), ("033780","KT&G","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("051900","LG생활건강","KOSPI"), ("000810","삼성화재","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("068270","셀트리온","KOSDAQ"), ("034220","LG디스플레이","KOSPI"), ("009540","현대중공업","KOSPI"), ("002790","아모레G","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("003550","LG","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("010950","S-Oil","KOSPI"), ("086790","하나금융지주","KOSPI"), ("010130","고려아연","KOSPI"), ("000030","우리은행","KOSPI"), ("066570","LG전자","KOSPI"), ("030200","KT","KOSPI"), ("035250","강원랜드","KOSPI"), ("004020","현대제철","KOSPI"), ("006400","삼성SDI","KOSPI"), ("161390","한국타이어","KOSPI"), ("024110","기업은행","KOSPI"), ("023530","롯데쇼핑","KOSPI"), ("021240","코웨이","KOSPI"), ("047810","한국항공우주","KOSPI"), ("086280","현대글로비스","KOSPI"), ("088350","한화생명","KOSPI"), ("018880","한온시스템","KOSPI"), ("001040","CJ","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("035720","카카오","KOSDAQ"), ("004800","효성","KOSPI"), ("139480","이마트","KOSPI"), ("078930","GS","KOSPI"), ("032640","LG유플러스","KOSPI"), ("000720","현대건설","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("009240","한샘","KOSPI"), ("029780","삼성카드","KOSPI"), ("036460","한국가스공사","KOSPI"), ("005830","동부화재","KOSPI"), ("000120","CJ대한통운","KOSPI"), ("009830","한화케미칼","KOSPI"), ("027410","BGF리테일","KOSPI"), ("001800","오리온","KOSPI"), ("002380","KCC","KOSPI"), ("009150","삼성전기","KOSPI"), ("007070","GS리테일","KOSPI"), ("010140","삼성중공업","KOSPI"), ("241560","두산밥캣","KOSPI"), ("008930","한미사이언스","KOSPI"), ("012630","현대산업","KOSPI"), ("012750","에스원","KOSPI"), ("128940","한미약품","KOSPI"), ("047050","포스코대우","KOSPI"), ("000210","대림산업","KOSPI"), ("034020","두산중공업","KOSPI"), ("138930","BNK금융지주","KOSPI"), ("001450","현대해상","KOSPI"), ("026960","동서","KOSPI"), ("130960","CJ E&M","KOSDAQ"), ("005940","NH투자증권","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("000880","한화","KOSPI"), ("069960","현대백화점","KOSPI"), ("004990","롯데제과","KOSPI"), ("011780","금호석유","KOSPI"), ("051600","한전KPS","KOSPI"), ("016360","삼성증권","KOSPI"), ("006800","미래에셋대우","KOSPI"), ("037620","미래에셋증권","KOSPI"), ("071050","한국금융지주","KOSPI"), ("012450","한화테크윈","KOSPI"), ("007310","오뚜기","KOSPI"), ("000150","두산","KOSPI"), ("000100","유한양행","KOSPI"), ("204320","만도","KOSPI"), ("028670","팬오션","KOSPI"), ("047040","대우건설","KOSPI"), ("011070","LG이노텍","KOSPI"), ("004370","농심","KOSPI"), ("028050","삼성엔지니어링","KOSPI"), ("086900","메디톡스","KOSDAQ")],
    2017: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("005380","현대차","KOSPI"), ("005490","POSCO","KOSPI"), ("035420","NAVER","KOSPI"), ("051910","LG화학","KOSPI"), ("068270","셀트리온","KOSDAQ"), ("105560","KB금융","KOSPI"), ("012330","현대모비스","KOSPI"), ("032830","삼성생명","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("015760","한국전력","KOSPI"), ("028260","삼성물산","KOSPI"), ("055550","신한지주","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("034730","SK","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("051900","LG생활건강","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("066570","LG전자","KOSPI"), ("251270","넷마블게임즈","KOSPI"), ("033780","KT&G","KOSPI"), ("003550","LG","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("091990","셀트리온헬스케어","KOSDAQ"), ("086790","하나금융지주","KOSPI"), ("006400","삼성SDI","KOSPI"), ("000270","기아차","KOSPI"), ("010950","S-Oil","KOSPI"), ("000810","삼성화재","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("002790","아모레G","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("000030","우리은행","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("035720","카카오","KOSPI"), ("010130","고려아연","KOSPI"), ("024110","기업은행","KOSPI"), ("030200","KT","KOSPI"), ("004020","현대제철","KOSPI"), ("139480","이마트","KOSPI"), ("009150","삼성전기","KOSPI"), ("035250","강원랜드","KOSPI"), ("018880","한온시스템","KOSPI"), ("021240","코웨이","KOSPI"), ("008930","한미사이언스","KOSPI"), ("161390","한국타이어","KOSPI"), ("128940","한미약품","KOSPI"), ("215600","신라젠","KOSDAQ"), ("267250","현대로보틱스","KOSPI"), ("006800","미래에셋대우","KOSPI"), ("032640","LG유플러스","KOSPI"), ("088350","한화생명","KOSPI"), ("078930","GS","KOSPI"), ("009540","현대중공업","KOSPI"), ("023530","롯데쇼핑","KOSPI"), ("001040","CJ","KOSPI"), ("009830","한화케미칼","KOSPI"), ("086280","현대글로비스","KOSPI"), ("005830","DB손해보험","KOSPI"), ("004800","효성","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("004990","롯데지주","KOSPI"), ("047810","한국항공우주","KOSPI"), ("029780","삼성카드","KOSPI"), ("079440","아이엔지생명","KOSPI"), ("009240","한샘","KOSPI"), ("001450","현대해상","KOSPI"), ("271560","오리온","KOSPI"), ("012750","에스원","KOSPI"), ("000720","현대건설","KOSPI"), ("002380","KCC","KOSPI"), ("036460","한국가스공사","KOSPI"), ("005940","NH투자증권","KOSPI"), ("071050","한국금융지주","KOSPI"), ("130960","CJ E&M","KOSDAQ"), ("282330","BGF리테일","KOSPI"), ("241560","두산밥캣","KOSPI"), ("011070","LG이노텍","KOSPI"), ("008770","호텔신라","KOSPI"), ("016360","삼성증권","KOSPI"), ("010060","OCI","KOSPI"), ("003490","대한항공","KOSPI"), ("000120","CJ대한통운","KOSPI"), ("950160","티슈진(Reg.S)","KOSDAQ"), ("000880","한화","KOSPI"), ("007070","GS리테일","KOSPI"), ("138930","BNK금융지주","KOSPI"), ("011780","금호석유","KOSPI"), ("263750","펄어비스","KOSDAQ"), ("004170","신세계","KOSPI"), ("012630","현대산업","KOSPI"), ("026960","동서","KOSPI"), ("204320","만도","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("000210","대림산업","KOSPI"), ("010140","삼성중공업","KOSPI"), ("016170","로엔","KOSDAQ"), ("028670","팬오션","KOSPI"), ("007310","오뚜기","KOSPI")],
    2018: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("068270","셀트리온","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("005380","현대차","KOSPI"), ("051910","LG화학","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("015760","한국전력","KOSPI"), ("005490","POSCO","KOSPI"), ("035420","NAVER","KOSPI"), ("028260","삼성물산","KOSPI"), ("105560","KB금융","KOSPI"), ("055550","신한지주","KOSPI"), ("012330","현대모비스","KOSPI"), ("034730","SK","KOSPI"), ("051900","LG생활건강","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("032830","삼성생명","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("006400","삼성SDI","KOSPI"), ("033780","KT&G","KOSPI"), ("000270","기아차","KOSPI"), ("000810","삼성화재","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("003550","LG","KOSPI"), ("010950","S-Oil","KOSPI"), ("086790","하나금융지주","KOSPI"), ("091990","셀트리온헬스케어","KOSDAQ"), ("000030","우리은행","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("066570","LG전자","KOSPI"), ("251270","넷마블","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("009540","현대중공업","KOSPI"), ("035720","카카오","KOSPI"), ("010130","고려아연","KOSPI"), ("024110","기업은행","KOSPI"), ("030200","KT","KOSPI"), ("009150","삼성전기","KOSPI"), ("032640","LG유플러스","KOSPI"), ("035250","강원랜드","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("004990","롯데지주","KOSPI"), ("000720","현대건설","KOSPI"), ("004020","현대제철","KOSPI"), ("002790","아모레G","KOSPI"), ("023530","롯데쇼핑","KOSPI"), ("018880","한온시스템","KOSPI"), ("267250","현대중공업지주","KOSPI"), ("021240","코웨이","KOSPI"), ("128940","한미약품","KOSPI"), ("215600","신라젠","KOSDAQ"), ("139480","이마트","KOSPI"), ("008930","한미사이언스","KOSPI"), ("005830","DB손해보험","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("161390","한국타이어","KOSPI"), ("086280","현대글로비스","KOSPI"), ("078930","GS","KOSPI"), ("271560","오리온","KOSPI"), ("010140","삼성중공업","KOSPI"), ("036460","한국가스공사","KOSPI"), ("035760","CJ ENM","KOSDAQ"), ("006800","미래에셋대우","KOSPI"), ("084990","바이로메드","KOSDAQ"), ("029780","삼성카드","KOSPI"), ("012750","에스원","KOSPI"), ("000120","CJ대한통운","KOSPI"), ("003670","포스코켐텍","KOSDAQ"), ("005940","NH투자증권","KOSPI"), ("001450","현대해상","KOSPI"), ("088350","한화생명","KOSPI"), ("042660","대우조선해양","KOSPI"), ("000210","대림산업","KOSPI"), ("001040","CJ","KOSPI"), ("282330","BGF리테일","KOSPI"), ("006360","GS건설","KOSPI"), ("028050","삼성엔지니어링","KOSPI"), ("071050","한국금융지주","KOSPI"), ("009830","한화케미칼","KOSPI"), ("081660","휠라코리아","KOSPI"), ("086900","메디톡스","KOSDAQ"), ("002380","KCC","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("003410","쌍용양회","KOSPI"), ("241560","두산밥캣","KOSPI"), ("003490","대한항공","KOSPI"), ("028300","에이치엘비","KOSDAQ"), ("007070","GS리테일","KOSPI"), ("047810","한국항공우주","KOSPI"), ("008770","호텔신라","KOSPI"), ("017800","현대엘리베이","KOSPI"), ("016360","삼성증권","KOSPI"), ("263750","펄어비스","KOSDAQ"), ("011780","금호석유","KOSPI"), ("950160","코오롱티슈진","KOSDAQ"), ("007310","오뚜기","KOSPI"), ("008560","메리츠종금증권","KOSPI"), ("253450","스튜디오드래곤","KOSDAQ"), ("030000","제일기획","KOSPI")],
    2019: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("035420","NAVER","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("005380","현대차","KOSPI"), ("012330","현대모비스","KOSPI"), ("068270","셀트리온","KOSPI"), ("051910","LG화학","KOSPI"), ("005490","POSCO","KOSPI"), ("028260","삼성물산","KOSPI"), ("055550","신한지주","KOSPI"), ("105560","KB금융","KOSPI"), ("051900","LG생활건강","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("034730","SK","KOSPI"), ("000270","기아차","KOSPI"), ("015760","한국전력","KOSPI"), ("006400","삼성SDI","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("032830","삼성생명","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("035720","카카오","KOSPI"), ("033780","KT&G","KOSPI"), ("003550","LG","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("066570","LG전자","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("000810","삼성화재","KOSPI"), ("086790","하나금융지주","KOSPI"), ("010950","S-Oil","KOSPI"), ("009150","삼성전기","KOSPI"), ("009540","한국조선해양","KOSPI"), ("316140","우리금융지주","KOSPI"), ("010130","고려아연","KOSPI"), ("251270","넷마블","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("091990","셀트리온헬스케어","KOSDAQ"), ("030200","KT","KOSPI"), ("021240","웅진코웨이","KOSPI"), ("002790","아모레G","KOSPI"), ("024110","기업은행","KOSPI"), ("035250","강원랜드","KOSPI"), ("032640","LG유플러스","KOSPI"), ("018880","한온시스템","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("267250","현대중공업지주","KOSPI"), ("086280","현대글로비스","KOSPI"), ("006800","미래에셋대우","KOSPI"), ("028300","에이치엘비","KOSDAQ"), ("078930","GS","KOSPI"), ("000720","현대건설","KOSPI"), ("010140","삼성중공업","KOSPI"), ("029780","삼성카드","KOSPI"), ("004020","현대제철","KOSPI"), ("271560","오리온","KOSPI"), ("161390","한국타이어앤테크놀로지","KOSPI"), ("004990","롯데지주","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("071050","한국금융지주","KOSPI"), ("023530","롯데쇼핑","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("028050","삼성엔지니어링","KOSPI"), ("005830","DB손해보험","KOSPI"), ("005940","NH투자증권","KOSPI"), ("008770","호텔신라","KOSPI"), ("012750","에스원","KOSPI"), ("139480","이마트","KOSPI"), ("000120","CJ대한통운","KOSPI"), ("035760","CJ ENM","KOSDAQ"), ("036460","한국가스공사","KOSPI"), ("016360","삼성증권","KOSPI"), ("241560","두산밥캣","KOSPI"), ("128940","한미약품","KOSPI"), ("047810","한국항공우주","KOSPI"), ("011070","LG이노텍","KOSPI"), ("081660","휠라코리아","KOSPI"), ("000210","대림산업","KOSPI"), ("009830","한화케미칼","KOSPI"), ("007070","GS리테일","KOSPI"), ("000100","유한양행","KOSPI"), ("003670","포스코케미칼","KOSPI"), ("042660","대우조선해양","KOSPI"), ("282330","BGF리테일","KOSPI"), ("003410","쌍용양회","KOSPI"), ("004170","신세계","KOSPI"), ("001040","CJ","KOSPI"), ("030000","제일기획","KOSPI"), ("003490","대한항공","KOSPI"), ("138930","BNK금융지주","KOSPI"), ("006360","GS건설","KOSPI"), ("008930","한미사이언스","KOSPI"), ("002380","KCC","KOSPI"), ("028670","팬오션","KOSPI"), ("263750","펄어비스","KOSDAQ"), ("001450","현대해상","KOSPI"), ("012510","더존비즈온","KOSPI"), ("180640","한진칼","KOSPI"), ("011780","금호석유","KOSPI"), ("008560","메리츠종금증권","KOSPI"), ("079440","오렌지라이프","KOSPI")],
    2020: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("051910","LG화학","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("068270","셀트리온","KOSPI"), ("035420","NAVER","KOSPI"), ("006400","삼성SDI","KOSPI"), ("005380","현대차","KOSPI"), ("035720","카카오","KOSPI"), ("028260","삼성물산","KOSPI"), ("051900","LG생활건강","KOSPI"), ("000270","기아차","KOSPI"), ("091990","셀트리온헬스케어","KOSDAQ"), ("012330","현대모비스","KOSPI"), ("005490","POSCO","KOSPI"), ("066570","LG전자","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("105560","KB금융","KOSPI"), ("015760","한국전력","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("034730","SK","KOSPI"), ("055550","신한지주","KOSPI"), ("032830","삼성생명","KOSPI"), ("003550","LG","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("009150","삼성전기","KOSPI"), ("326030","SK바이오팜","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("033780","KT&G","KOSPI"), ("251270","넷마블","KOSPI"), ("086790","하나금융지주","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("000810","삼성화재","KOSPI"), ("018880","한온시스템","KOSPI"), ("068760","셀트리온제약","KOSDAQ"), ("010950","S-Oil","KOSPI"), ("009540","한국조선해양","KOSPI"), ("009830","한화솔루션","KOSPI"), ("010130","고려아연","KOSPI"), ("316140","우리금융지주","KOSPI"), ("086280","현대글로비스","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("019170","신풍제약","KOSPI"), ("024110","기업은행","KOSPI"), ("003670","포스코케미칼","KOSPI"), ("030200","KT","KOSPI"), ("006800","미래에셋대우","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("352820","빅히트","KOSPI"), ("021240","코웨이","KOSPI"), ("004020","현대제철","KOSPI"), ("032640","LG유플러스","KOSPI"), ("096530","씨젠","KOSDAQ"), ("034020","두산중공업","KOSPI"), ("196170","알테오젠","KOSDAQ"), ("035250","강원랜드","KOSPI"), ("008930","한미사이언스","KOSPI"), ("000100","유한양행","KOSPI"), ("271560","오리온","KOSPI"), ("028300","에이치엘비","KOSDAQ"), ("161390","한국타이어앤테크놀로지","KOSPI"), ("006280","녹십자","KOSPI"), ("003490","대한항공","KOSPI"), ("285130","SK케미칼","KOSPI"), ("011200","HMM","KOSPI"), ("002790","아모레G","KOSPI"), ("267250","현대중공업지주","KOSPI"), ("010140","삼성중공업","KOSPI"), ("011780","금호석유","KOSPI"), ("071050","한국금융지주","KOSPI"), ("128940","한미약품","KOSPI"), ("011070","LG이노텍","KOSPI"), ("139480","이마트","KOSPI"), ("180640","한진칼","KOSPI"), ("000720","현대건설","KOSPI"), ("000120","CJ대한통운","KOSPI"), ("036490","SK머티리얼즈","KOSDAQ"), ("029780","삼성카드","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("004990","롯데지주","KOSPI"), ("016360","삼성증권","KOSPI"), ("247540","에코프로비엠","KOSDAQ"), ("011790","SKC","KOSPI"), ("336260","두산퓨얼셀","KOSPI"), ("078930","GS","KOSPI"), ("293490","카카오게임즈","KOSDAQ"), ("263750","펄어비스","KOSDAQ"), ("026960","동서","KOSPI"), ("003410","쌍용양회","KOSPI"), ("008770","호텔신라","KOSPI"), ("012750","에스원","KOSPI"), ("032500","케이엠더블유","KOSDAQ"), ("005940","NH투자증권","KOSPI"), ("012510","더존비즈온","KOSPI"), ("005830","DB손해보험","KOSPI"), ("095700","제넥신","KOSDAQ"), ("112610","씨에스윈드","KOSPI"), ("035760","CJ ENM","KOSDAQ"), ("006360","GS건설","KOSPI")],
    2021: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("035420","NAVER","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("035720","카카오","KOSPI"), ("006400","삼성SDI","KOSPI"), ("005380","현대차","KOSPI"), ("051910","LG화학","KOSPI"), ("000270","기아","KOSPI"), ("323410","카카오뱅크","KOSPI"), ("068270","셀트리온","KOSPI"), ("012330","현대모비스","KOSPI"), ("005490","POSCO","KOSPI"), ("377300","카카오페이","KOSPI"), ("105560","KB금융","KOSPI"), ("066570","LG전자","KOSPI"), ("259960","크래프톤","KOSPI"), ("028260","삼성물산","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("055550","신한지주","KOSPI"), ("034730","SK","KOSPI"), ("302440","SK바이오사이언스","KOSPI"), ("051900","LG생활건강","KOSPI"), ("009150","삼성전기","KOSPI"), ("352820","하이브","KOSPI"), ("015760","한국전력","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("011200","HMM","KOSPI"), ("032830","삼성생명","KOSPI"), ("003550","LG","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("086790","하나금융지주","KOSPI"), ("091990","셀트리온헬스케어","KOSDAQ"), ("018260","삼성에스디에스","KOSPI"), ("361610","SK아이이테크놀로지","KOSPI"), ("003670","포스코케미칼","KOSPI"), ("247540","에코프로비엠","KOSDAQ"), ("033780","KT&G","KOSPI"), ("251270","넷마블","KOSPI"), ("034020","두산중공업","KOSPI"), ("003490","대한항공","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("010950","S-Oil","KOSPI"), ("010130","고려아연","KOSPI"), ("000810","삼성화재","KOSPI"), ("402340","SK스퀘어","KOSPI"), ("316140","우리금융지주","KOSPI"), ("263750","펄어비스","KOSDAQ"), ("034220","LG디스플레이","KOSPI"), ("011070","LG이노텍","KOSPI"), ("329180","현대중공업","KOSPI"), ("030200","KT","KOSPI"), ("066970","엘앤에프","KOSDAQ"), ("024110","기업은행","KOSPI"), ("326030","SK바이오팜","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("383220","F&F","KOSPI"), ("018880","한온시스템","KOSPI"), ("293490","카카오게임즈","KOSDAQ"), ("009830","한화솔루션","KOSPI"), ("009540","한국조선해양","KOSPI"), ("011790","SKC","KOSPI"), ("086280","현대글로비스","KOSPI"), ("020150","일진머티리얼즈","KOSPI"), ("032640","LG유플러스","KOSPI"), ("112040","위메이드","KOSDAQ"), ("138040","메리츠금융지주","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("137310","에스디바이오센서","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("006800","미래에셋증권","KOSPI"), ("021240","코웨이","KOSPI"), ("004020","현대제철","KOSPI"), ("035250","강원랜드","KOSPI"), ("011780","금호석유","KOSPI"), ("010140","삼성중공업","KOSPI"), ("000720","현대건설","KOSPI"), ("161390","한국타이어앤테크놀로지","KOSPI"), ("068760","셀트리온제약","KOSDAQ"), ("071050","한국금융지주","KOSPI"), ("028050","삼성엔지니어링","KOSPI"), ("000100","유한양행","KOSPI"), ("267250","현대중공업지주","KOSPI"), ("139480","이마트","KOSPI"), ("180640","한진칼","KOSPI"), ("271560","오리온","KOSPI"), ("241560","두산밥캣","KOSPI"), ("000060","메리츠화재","KOSPI"), ("016360","삼성증권","KOSPI"), ("003410","쌍용C&E","KOSPI"), ("005830","DB손해보험","KOSPI"), ("307950","현대오토에버","KOSPI"), ("005940","NH투자증권","KOSPI"), ("028300","에이치엘비","KOSDAQ"), ("002790","아모레G","KOSPI"), ("029780","삼성카드","KOSPI"), ("008930","한미사이언스","KOSPI"), ("078930","GS","KOSPI"), ("036460","한국가스공사","KOSPI"), ("008560","메리츠증권","KOSPI")],
    2022: [("005930","삼성전자","KOSPI"), ("373220","LG에너지솔루션","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("051910","LG화학","KOSPI"), ("006400","삼성SDI","KOSPI"), ("005380","현대차","KOSPI"), ("035420","NAVER","KOSPI"), ("000270","기아","KOSPI"), ("035720","카카오","KOSPI"), ("005490","POSCO홀딩스","KOSPI"), ("068270","셀트리온","KOSPI"), ("028260","삼성물산","KOSPI"), ("105560","KB금융","KOSPI"), ("012330","현대모비스","KOSPI"), ("055550","신한지주","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("032830","삼성생명","KOSPI"), ("066570","LG전자","KOSPI"), ("034730","SK","KOSPI"), ("015760","한국전력","KOSPI"), ("003670","포스코케미칼","KOSPI"), ("033780","KT&G","KOSPI"), ("086790","하나금융지주","KOSPI"), ("003550","LG","KOSPI"), ("323410","카카오뱅크","KOSPI"), ("051900","LG생활건강","KOSPI"), ("010130","고려아연","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("329180","현대중공업","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("034020","두산에너빌리티","KOSPI"), ("009150","삼성전기","KOSPI"), ("011200","HMM","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("000810","삼성화재","KOSPI"), ("010950","S-Oil","KOSPI"), ("091990","셀트리온헬스케어","KOSDAQ"), ("247540","에코프로비엠","KOSDAQ"), ("030200","KT","KOSPI"), ("003490","대한항공","KOSPI"), ("316140","우리금융지주","KOSPI"), ("259960","크래프톤","KOSPI"), ("009830","한화솔루션","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("024110","기업은행","KOSPI"), ("377300","카카오페이","KOSPI"), ("352820","하이브","KOSPI"), ("066970","엘앤에프","KOSDAQ"), ("086280","현대글로비스","KOSPI"), ("011170","롯데케미칼","KOSPI"), ("011070","LG이노텍","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("326030","SK바이오팜","KOSPI"), ("302440","SK바이오사이언스","KOSPI"), ("383220","F&F","KOSPI"), ("000060","메리츠화재","KOSPI"), ("138040","메리츠금융지주","KOSPI"), ("251270","넷마블","KOSPI"), ("271560","오리온","KOSPI"), ("009540","한국조선해양","KOSPI"), ("035250","강원랜드","KOSPI"), ("047810","한국항공우주","KOSPI"), ("032640","LG유플러스","KOSPI"), ("402340","SK스퀘어","KOSPI"), ("005830","DB손해보험","KOSPI"), ("267250","HD현대","KOSPI"), ("010140","삼성중공업","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("028050","삼성엔지니어링","KOSPI"), ("018880","한온시스템","KOSPI"), ("000100","유한양행","KOSPI"), ("021240","코웨이","KOSPI"), ("004020","현대제철","KOSPI"), ("078930","GS","KOSPI"), ("000720","현대건설","KOSPI"), ("161390","한국타이어앤테크놀로지","KOSPI"), ("008560","메리츠증권","KOSPI"), ("361610","SK아이이테크놀로지","KOSPI"), ("006800","미래에셋증권","KOSPI"), ("012450","한화에어로스페이스","KOSPI"), ("011780","금호석유","KOSPI"), ("293490","카카오게임즈","KOSDAQ"), ("128940","한미약품","KOSPI"), ("282330","BGF리테일","KOSPI"), ("241560","두산밥캣","KOSPI"), ("029780","삼성카드","KOSPI"), ("010620","현대미포조선","KOSPI"), ("011790","SKC","KOSPI"), ("036460","한국가스공사","KOSPI"), ("028300","HLB","KOSDAQ"), ("008770","호텔신라","KOSPI"), ("004990","롯데지주","KOSPI"), ("137310","에스디바이오센서","KOSPI"), ("064350","현대로템","KOSPI"), ("028670","팬오션","KOSPI"), ("071050","한국금융지주","KOSPI"), ("007070","GS리테일","KOSPI"), ("005940","NH투자증권","KOSPI")],
    2023: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("373220","LG에너지솔루션","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("005380","현대차","KOSPI"), ("005490","POSCO홀딩스","KOSPI"), ("000270","기아","KOSPI"), ("035420","NAVER","KOSPI"), ("051910","LG화학","KOSPI"), ("006400","삼성SDI","KOSPI"), ("068270","셀트리온","KOSPI"), ("247540","에코프로비엠","KOSDAQ"), ("003670","포스코퓨처엠","KOSPI"), ("035720","카카오","KOSPI"), ("028260","삼성물산","KOSPI"), ("012330","현대모비스","KOSPI"), ("105560","KB금융","KOSPI"), ("055550","신한지주","KOSPI"), ("086520","에코프로","KOSDAQ"), ("066570","LG전자","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("032830","삼성생명","KOSPI"), ("323410","카카오뱅크","KOSPI"), ("003550","LG","KOSPI"), ("011200","HMM","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("034730","SK","KOSPI"), ("450080","에코프로머티","KOSPI"), ("086790","하나금융지주","KOSPI"), ("091990","셀트리온헬스케어","KOSDAQ"), ("000810","삼성화재","KOSPI"), ("015760","한국전력","KOSPI"), ("138040","메리츠금융지주","KOSPI"), ("033780","KT&G","KOSPI"), ("329180","HD현대중공업","KOSPI"), ("009150","삼성전기","KOSPI"), ("022100","포스코DX","KOSDAQ"), ("047050","포스코인터내셔널","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("010130","고려아연","KOSPI"), ("034020","두산에너빌리티","KOSPI"), ("316140","우리금융지주","KOSPI"), ("352820","하이브","KOSPI"), ("024110","기업은행","KOSPI"), ("259960","크래프톤","KOSPI"), ("030200","KT","KOSPI"), ("003490","대한항공","KOSPI"), ("009540","HD한국조선해양","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("326030","SK바이오팜","KOSPI"), ("010950","S-Oil","KOSPI"), ("042660","한화오션","KOSPI"), ("454910","두산로보틱스","KOSPI"), ("066970","엘앤에프","KOSDAQ"), ("402340","SK스퀘어","KOSPI"), ("086280","현대글로비스","KOSPI"), ("010140","삼성중공업","KOSPI"), ("009830","한화솔루션","KOSPI"), ("377300","카카오페이","KOSPI"), ("028300","HLB","KOSDAQ"), ("011170","롯데케미칼","KOSPI"), ("001570","금양","KOSPI"), ("012450","한화에어로스페이스","KOSPI"), ("042700","한미반도체","KOSPI"), ("005830","DB손해보험","KOSPI"), ("307950","현대오토에버","KOSPI"), ("028050","삼성엔지니어링","KOSPI"), ("011070","LG이노텍","KOSPI"), ("361610","SK아이이테크놀로지","KOSPI"), ("161390","한국타이어앤테크놀로지","KOSPI"), ("051900","LG생활건강","KOSPI"), ("302440","SK바이오사이언스","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("000100","유한양행","KOSPI"), ("196170","알테오젠","KOSDAQ"), ("241560","두산밥캣","KOSPI"), ("267250","HD현대","KOSPI"), ("251270","넷마블","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("047810","한국항공우주","KOSPI"), ("004020","현대제철","KOSPI"), ("180640","한진칼","KOSPI"), ("005070","코스모신소재","KOSPI"), ("006800","미래에셋증권","KOSPI"), ("271560","오리온","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("032640","LG유플러스","KOSPI"), ("128940","한미약품","KOSPI"), ("021240","코웨이","KOSPI"), ("018880","한온시스템","KOSPI"), ("000720","현대건설","KOSPI"), ("078930","GS","KOSPI"), ("011780","금호석유","KOSPI"), ("029780","삼성카드","KOSPI"), ("068760","셀트리온제약","KOSDAQ"), ("403870","HPSP","KOSDAQ"), ("035900","JYP Ent.","KOSDAQ"), ("016360","삼성증권","KOSPI"), ("011790","SKC","KOSPI")],
    2024: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("373220","LG에너지솔루션","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("005380","현대차","KOSPI"), ("068270","셀트리온","KOSPI"), ("000270","기아","KOSPI"), ("105560","KB금융","KOSPI"), ("035420","NAVER","KOSPI"), ("329180","HD현대중공업","KOSPI"), ("055550","신한지주","KOSPI"), ("012330","현대모비스","KOSPI"), ("005490","POSCO홀딩스","KOSPI"), ("010130","고려아연","KOSPI"), ("028260","삼성물산","KOSPI"), ("138040","메리츠금융지주","KOSPI"), ("032830","삼성생명","KOSPI"), ("051910","LG화학","KOSPI"), ("006400","삼성SDI","KOSPI"), ("000810","삼성화재","KOSPI"), ("035720","카카오","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("196170","알테오젠","KOSDAQ"), ("086790","하나금융지주","KOSPI"), ("009540","HD한국조선해양","KOSPI"), ("011200","HMM","KOSPI"), ("259960","크래프톤","KOSPI"), ("012450","한화에어로스페이스","KOSPI"), ("267260","HD현대일렉트릭","KOSPI"), ("066570","LG전자","KOSPI"), ("033780","KT&G","KOSPI"), ("015760","한국전력","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("042660","한화오션","KOSPI"), ("024110","기업은행","KOSPI"), ("316140","우리금융지주","KOSPI"), ("003550","LG","KOSPI"), ("034020","두산에너빌리티","KOSPI"), ("030200","KT","KOSPI"), ("003670","포스코퓨처엠","KOSPI"), ("247540","에코프로비엠","KOSDAQ"), ("402340","SK스퀘어","KOSPI"), ("323410","카카오뱅크","KOSPI"), ("010140","삼성중공업","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("028300","HLB","KOSDAQ"), ("000100","유한양행","KOSPI"), ("034730","SK","KOSPI"), ("009150","삼성전기","KOSPI"), ("086280","현대글로비스","KOSPI"), ("326030","SK바이오팜","KOSPI"), ("003490","대한항공","KOSPI"), ("352820","하이브","KOSPI"), ("042700","한미반도체","KOSPI"), ("086520","에코프로","KOSDAQ"), ("005830","DB손해보험","KOSPI"), ("443060","HD현대마린솔루션","KOSPI"), ("047050","포스코인터내셔널","KOSPI"), ("267250","HD현대","KOSPI"), ("010950","S-Oil","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("003230","삼양식품","KOSPI"), ("064350","현대로템","KOSPI"), ("010620","HD현대미포","KOSPI"), ("047810","한국항공우주","KOSPI"), ("088980","맥쿼리인프라","KOSPI"), ("180640","한진칼","KOSPI"), ("021240","코웨이","KOSPI"), ("079550","LIG넥스원","KOSPI"), ("010120","LS ELECTRIC","KOSPI"), ("051900","LG생활건강","KOSPI"), ("161390","한국타이어앤테크놀로지","KOSPI"), ("006800","미래에셋증권","KOSPI"), ("450080","에코프로머티","KOSPI"), ("029780","삼성카드","KOSPI"), ("005940","NH투자증권","KOSPI"), ("034220","LG디스플레이","KOSPI"), ("032640","LG유플러스","KOSPI"), ("251270","넷마블","KOSPI"), ("272210","한화시스템","KOSPI"), ("000150","두산","KOSPI"), ("241560","두산밥캣","KOSPI"), ("271560","오리온","KOSPI"), ("036570","엔씨소프트","KOSPI"), ("141080","리가켐바이오","KOSDAQ"), ("011790","SKC","KOSPI"), ("071050","한국금융지주","KOSPI"), ("302440","SK바이오사이언스","KOSPI"), ("016360","삼성증권","KOSPI"), ("097950","CJ제일제당","KOSPI"), ("011070","LG이노텍","KOSPI"), ("462870","시프트업","KOSPI"), ("298040","효성중공업","KOSPI"), ("078930","GS","KOSPI"), ("128940","한미약품","KOSPI"), ("145020","휴젤","KOSDAQ"), ("377300","카카오페이","KOSPI"), ("000250","삼천당제약","KOSDAQ"), ("307950","현대오토에버","KOSPI"), ("035250","강원랜드","KOSPI")],
    2025: [("005930","삼성전자","KOSPI"), ("000660","SK하이닉스","KOSPI"), ("373220","LG에너지솔루션","KOSPI"), ("207940","삼성바이오로직스","KOSPI"), ("005380","현대차","KOSPI"), ("329180","HD현대중공업","KOSPI"), ("402340","SK스퀘어","KOSPI"), ("012450","한화에어로스페이스","KOSPI"), ("034020","두산에너빌리티","KOSPI"), ("105560","KB금융","KOSPI"), ("000270","기아","KOSPI"), ("068270","셀트리온","KOSPI"), ("028260","삼성물산","KOSPI"), ("035420","NAVER","KOSPI"), ("055550","신한지주","KOSPI"), ("042660","한화오션","KOSPI"), ("012330","현대모비스","KOSPI"), ("032830","삼성생명","KOSPI"), ("015760","한국전력","KOSPI"), ("009540","HD한국조선해양","KOSPI"), ("267260","HD현대일렉트릭","KOSPI"), ("035720","카카오","KOSPI"), ("086790","하나금융지주","KOSPI"), ("005490","POSCO홀딩스","KOSPI"), ("010130","고려아연","KOSPI"), ("196170","알테오젠","KOSDAQ"), ("051910","LG화학","KOSPI"), ("000810","삼성화재","KOSPI"), ("006400","삼성SDI","KOSPI"), ("010140","삼성중공업","KOSPI"), ("316140","우리금융지주","KOSPI"), ("064350","현대로템","KOSPI"), ("138040","메리츠금융지주","KOSPI"), ("011200","HMM","KOSPI"), ("009150","삼성전기","KOSPI"), ("034730","SK","KOSPI"), ("0126Z0","삼성에피스홀딩스","KOSPI"), ("096770","SK이노베이션","KOSPI"), ("033780","KT&G","KOSPI"), ("024110","기업은행","KOSPI"), ("003670","포스코퓨처엠","KOSPI"), ("298040","효성중공업","KOSPI"), ("066570","LG전자","KOSPI"), ("267250","HD현대","KOSPI"), ("247540","에코프로비엠","KOSDAQ"), ("352820","하이브","KOSPI"), ("010120","LS ELECTRIC","KOSPI"), ("086280","현대글로비스","KOSPI"), ("018260","삼성에스디에스","KOSPI"), ("030200","KT","KOSPI"), ("006800","미래에셋증권","KOSPI"), ("000150","두산","KOSPI"), ("003550","LG","KOSPI"), ("086520","에코프로","KOSDAQ"), ("042700","한미반도체","KOSPI"), ("259960","크래프톤","KOSPI"), ("017670","SK텔레콤","KOSPI"), ("047810","한국항공우주","KOSPI"), ("298380","에이비엘바이오","KOSDAQ"), ("323410","카카오뱅크","KOSPI"), ("272210","한화시스템","KOSPI"), ("326030","SK바이오팜","KOSPI"), ("010950","S-Oil","KOSPI"), ("005830","DB손해보험","KOSPI"), ("003230","삼양식품","KOSPI"), ("079550","LIG넥스원","KOSPI"), ("277810","레인보우로보틱스","KOSDAQ"), ("307950","현대오토에버","KOSPI"), ("071050","한국금융지주","KOSPI"), ("000100","유한양행","KOSPI"), ("007660","이수페타시스","KOSPI"), ("047050","포스코인터내셔널","KOSPI"), ("443060","HD현대마린솔루션","KOSPI"), ("278470","에이피알","KOSPI"), ("003490","대한항공","KOSPI"), ("180640","한진칼","KOSPI"), ("000720","현대건설","KOSPI"), ("039490","키움증권","KOSPI"), ("005940","NH투자증권","KOSPI"), ("161390","한국타이어앤테크놀로지","KOSPI"), ("090430","아모레퍼시픽","KOSPI"), ("016360","삼성증권","KOSPI"), ("028300","HLB","KOSDAQ"), ("377300","카카오페이","KOSPI"), ("950160","코오롱티슈진","KOSDAQ"), ("029780","삼성카드","KOSPI"), ("011070","LG이노텍","KOSPI"), ("141080","리가켐바이오","KOSDAQ"), ("006260","LS","KOSPI"), ("032640","LG유플러스","KOSPI"), ("021240","코웨이","KOSPI"), ("000880","한화","KOSPI"), ("064400","LG씨엔에스","KOSPI"), ("087010","펩트론","KOSDAQ"), ("034220","LG디스플레이","KOSPI"), ("128940","한미약품","KOSPI"), ("241560","두산밥캣","KOSPI"), ("000250","삼천당제약","KOSDAQ"), ("088980","맥쿼리인프라","KOSPI"), ("078930","GS","KOSPI")],
}
PIT_US_MEMBERS = {  # 연말: [(티커, 회사명)] 시총 내림차순, 티커는 현재 표기
    2015: [('AAPL','Apple Inc.'), ('GOOGL','Alphabet Inc.'), ('MSFT','Microsoft Corporation'), ('XOM','ExxonMobil Holdings Corporation'), ('BRK-B','Berkshire Hathaway Inc.'), ('AMZN','Amazon.com, Inc.'), ('GE','GE Aerospace'), ('META','Meta Platforms, Inc.'), ('JNJ','Johnson & Johnson'), ('WFC','Wells Fargo & Company'), ('JPM','JPMorgan Chase & Co.'), ('CHL','China Mobile Limited'), ('PTR','PetroChina Company Limited'), ('PG','The Procter & Gamble Company'), ('T','AT&T Inc.'), ('NVS','Novartis AG'), ('BABA','Alibaba Group Holding Limited'), ('PFE','Pfizer Inc.'), ('WMT','Walmart Inc.'), ('TM','Toyota Motor Corporation'), ('BUD','Anheuser-Busch InBev SA/NV'), ('VZ','Verizon Communications Inc.'), ('V','Visa Inc.'), ('KO','The Coca-Cola Company'), ('BAC','Bank of America Corporation'), ('DIS','The Walt Disney Company'), ('CVX','Chevron Corporation'), ('HD','The Home Depot, Inc.'), ('INTC','Intel Corporation'), ('C','Citigroup Inc.'), ('ORCL','Oracle Corporation'), ('HSBC','HSBC Holdings plc'), ('NVO','Novo Nordisk A/S'), ('MRK','Merck & Co., Inc.'), ('GILD','Gilead Sciences, Inc.'), ('PEP','PepsiCo, Inc.'), ('SHEL','Shell plc'), ('CMCSA','Comcast Corporation'), ('CSCO','Cisco Systems, Inc.'), ('PM','Philip Morris International Inc.'), ('BTI','British American Tobacco p.l.c.'), ('IBM','International Business Machines Corporation'), ('AGN','Allergan plc'), ('AMGN','Amgen Inc.'), ('LFC','China Life Insurance Company Limited'), ('BMY','Bristol-Myers Squibb Company'), ('MO','Altria Group, Inc.'), ('SNY','Sanofi'), ('UNH','UnitedHealth Group Incorporated'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('MA','Mastercard Incorporated'), ('MCD',"McDonald's Corporation"), ('CVS','CVS Health Corporation'), ('MDT','Medtronic plc'), ('TTE','TotalEnergies SE'), ('NKE','NIKE, Inc.'), ('GSK','GSK plc'), ('BA','The Boeing Company'), ('ABBV','AbbVie Inc.'), ('BP','BP p.l.c.'), ('SAP','SAP SE'), ('CELG','Celgene Corporation'), ('LLY','Eli Lilly and Company'), ('MMM','3M Company'), ('SBUX','Starbucks Corporation'), ('SNP','China Petroleum & Chemical Corporation (Sinopec)'), ('KHC','The Kraft Heinz Company'), ('MUFG','Mitsubishi UFJ Financial Group, Inc.'), ('SLB','SLB N.V.'), ('ACN','Accenture plc'), ('AZN','AstraZeneca PLC'), ('UPS','United Parcel Service, Inc.'), ('VOD','Vodafone Group Public Limited Company'), ('RTX','RTX Corporation'), ('HON','Honeywell International Inc.'), ('LYG','Lloyds Banking Group plc'), ('RY','Royal Bank of Canada'), ('GS','The Goldman Sachs Group, Inc.'), ('AIG','American International Group, Inc.'), ('QCOM','QUALCOMM Incorporated'), ('DEO','Diageo plc'), ('USB','U.S. Bancorp'), ('TD','The Toronto-Dominion Bank'), ('MDLZ','Mondelez International, Inc.'), ('COST','Costco Wholesale Corporation'), ('ABEV','Ambev S.A.'), ('LOW',"Lowe's Companies, Inc."), ('UBS','UBS Group AG'), ('BHP','BHP Group Limited'), ('AXP','American Express Company'), ('BIIB','Biogen Inc.'), ('ABT','Abbott Laboratories'), ('UNP','Union Pacific Corporation'), ('LMT','Lockheed Martin Corporation'), ('BIDU','Baidu, Inc.'), ('DHR','Danaher Corporation'), ('BKNG','Booking Holdings Inc.'), ('RAI','Reynolds American Inc.'), ('MS','Morgan Stanley'), ('SPG','Simon Property Group, Inc.')],
    2016: [('AAPL','Apple Inc.'), ('GOOGL','Alphabet Inc.'), ('MSFT','Microsoft Corporation'), ('BRK-B','Berkshire Hathaway Inc.'), ('XOM','ExxonMobil Holdings Corporation'), ('AMZN','Amazon.com, Inc.'), ('META','Meta Platforms, Inc.'), ('JNJ','Johnson & Johnson'), ('JPM','JPMorgan Chase & Co.'), ('GE','GE Aerospace'), ('WFC','Wells Fargo & Company'), ('T','AT&T Inc.'), ('PG','The Procter & Gamble Company'), ('BAC','Bank of America Corporation'), ('CVX','Chevron Corporation'), ('VZ','Verizon Communications Inc.'), ('BABA','Alibaba Group Holding Limited'), ('CHL','China Mobile Limited'), ('WMT','Walmart Inc.'), ('PTR','PetroChina Company Limited'), ('PFE','Pfizer Inc.'), ('V','Visa Inc.'), ('TM','Toyota Motor Corporation'), ('KO','The Coca-Cola Company'), ('SHEL','Shell plc'), ('NVS','Novartis AG'), ('INTC','Intel Corporation'), ('C','Citigroup Inc.'), ('BUD','Anheuser-Busch InBev SA/NV'), ('DIS','The Walt Disney Company'), ('CMCSA','Comcast Corporation'), ('HD','The Home Depot, Inc.'), ('MRK','Merck & Co., Inc.'), ('HSBC','HSBC Holdings plc'), ('IBM','International Business Machines Corporation'), ('ORCL','Oracle Corporation'), ('UNH','UnitedHealth Group Incorporated'), ('CSCO','Cisco Systems, Inc.'), ('PEP','PepsiCo, Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('PM','Philip Morris International Inc.'), ('BTI','British American Tobacco p.l.c.'), ('MO','Altria Group, Inc.'), ('TTE','TotalEnergies SE'), ('UL','Unilever PLC'), ('SLB','SLB N.V.'), ('BP','BP p.l.c.'), ('MA','Mastercard Incorporated'), ('AMGN','Amgen Inc.'), ('MMM','3M Company'), ('KHC','The Kraft Heinz Company'), ('SNY','Sanofi'), ('SAP','SAP SE'), ('ABBV','AbbVie Inc.'), ('MCD',"McDonald's Corporation"), ('RY','Royal Bank of Canada'), ('UPS','United Parcel Service, Inc.'), ('MDT','Medtronic plc'), ('BMY','Bristol-Myers Squibb Company'), ('QCOM','QUALCOMM Incorporated'), ('BA','The Boeing Company'), ('BHP','BHP Group Limited'), ('GS','The Goldman Sachs Group, Inc.'), ('GILD','Gilead Sciences, Inc.'), ('GSK','GSK plc'), ('NVO','Novo Nordisk A/S'), ('SNP','China Petroleum & Chemical Corporation (Sinopec)'), ('TD','The Toronto-Dominion Bank'), ('LFC','China Life Insurance Company Limited'), ('RTX','RTX Corporation'), ('CELG','Celgene Corporation'), ('HON','Honeywell International Inc.'), ('USB','U.S. Bancorp'), ('MUFG','Mitsubishi UFJ Financial Group, Inc.'), ('UNP','Union Pacific Corporation'), ('NKE','NIKE, Inc.'), ('CVS','CVS Health Corporation'), ('LLY','Eli Lilly and Company'), ('SBUX','Starbucks Corporation'), ('ACN','Accenture plc'), ('MS','Morgan Stanley'), ('AGN','Allergan plc'), ('RAI','Reynolds American Inc.'), ('CHTR','Charter Communications, Inc.'), ('ABEV','Ambev S.A.'), ('LMT','Lockheed Martin Corporation'), ('TXN','Texas Instruments Incorporated'), ('TWX','Time Warner Inc.'), ('BKNG','Booking Holdings Inc.'), ('DEO','Diageo plc'), ('AVGO','Broadcom Inc.'), ('COST','Costco Wholesale Corporation'), ('RIO','Rio Tinto Group'), ('AZN','AstraZeneca PLC'), ('MDLZ','Mondelez International, Inc.'), ('AXP','American Express Company'), ('BNS','The Bank of Nova Scotia'), ('AIG','American International Group, Inc.'), ('ITUB','Itaú Unibanco Holding S.A.'), ('VOD','Vodafone Group Public Limited Company')],
    2017: [('AAPL','Apple Inc.'), ('GOOGL','Alphabet Inc.'), ('MSFT','Microsoft Corporation'), ('AMZN','Amazon.com, Inc.'), ('META','Meta Platforms, Inc.'), ('BRK-B','Berkshire Hathaway Inc.'), ('BABA','Alibaba Group Holding Limited'), ('JNJ','Johnson & Johnson'), ('JPM','JPMorgan Chase & Co.'), ('XOM','ExxonMobil Holdings Corporation'), ('BAC','Bank of America Corporation'), ('WFC','Wells Fargo & Company'), ('WMT','Walmart Inc.'), ('SHEL','Shell plc'), ('V','Visa Inc.'), ('T','AT&T Inc.'), ('CVX','Chevron Corporation'), ('PG','The Procter & Gamble Company'), ('HD','The Home Depot, Inc.'), ('INTC','Intel Corporation'), ('VZ','Verizon Communications Inc.'), ('PFE','Pfizer Inc.'), ('BUD','Anheuser-Busch InBev SA/NV'), ('PTR','PetroChina Company Limited'), ('UNH','UnitedHealth Group Incorporated'), ('HSBC','HSBC Holdings plc'), ('CHL','China Mobile Limited'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('NVS','Novartis AG'), ('C','Citigroup Inc.'), ('ORCL','Oracle Corporation'), ('KO','The Coca-Cola Company'), ('TM','Toyota Motor Corporation'), ('CSCO','Cisco Systems, Inc.'), ('CMCSA','Comcast Corporation'), ('BA','The Boeing Company'), ('PEP','PepsiCo, Inc.'), ('UL','Unilever PLC'), ('DWDP','DowDuPont Inc.'), ('BTI','British American Tobacco p.l.c.'), ('PM','Philip Morris International Inc.'), ('DIS','The Walt Disney Company'), ('MA','Mastercard Incorporated'), ('ABBV','AbbVie Inc.'), ('MRK','Merck & Co., Inc.'), ('GE','GE Aerospace'), ('IBM','International Business Machines Corporation'), ('MMM','3M Company'), ('MCD',"McDonald's Corporation"), ('NVO','Novo Nordisk A/S'), ('MO','Altria Group, Inc.'), ('BP','BP p.l.c.'), ('SAP','SAP SE'), ('TTE','TotalEnergies SE'), ('AMGN','Amgen Inc.'), ('BHP','BHP Group Limited'), ('LFC','China Life Insurance Company Limited'), ('RY','Royal Bank of Canada'), ('NVDA','NVIDIA Corporation'), ('HON','Honeywell International Inc.'), ('SNY','Sanofi'), ('MDT','Medtronic plc'), ('SNP','China Petroleum & Chemical Corporation (Sinopec)'), ('TD','The Toronto-Dominion Bank'), ('UNP','Union Pacific Corporation'), ('AVGO','Broadcom Inc.'), ('MUFG','Mitsubishi UFJ Financial Group, Inc.'), ('TXN','Texas Instruments Incorporated'), ('UPS','United Parcel Service, Inc.'), ('NKE','NIKE, Inc.'), ('RTX','RTX Corporation'), ('ABEV','Ambev S.A.'), ('ACN','Accenture plc'), ('DEO','Diageo plc'), ('BMY','Bristol-Myers Squibb Company'), ('ABT','Abbott Laboratories'), ('GS','The Goldman Sachs Group, Inc.'), ('RIO','Rio Tinto Group'), ('MS','Morgan Stanley'), ('KHC','The Kraft Heinz Company'), ('QCOM','QUALCOMM Incorporated'), ('CAT','Caterpillar Inc.'), ('GILD','Gilead Sciences, Inc.'), ('SLB','SLB N.V.'), ('LLY','Eli Lilly and Company'), ('LMT','Lockheed Martin Corporation'), ('USB','U.S. Bancorp'), ('PYPL','PayPal Holdings, Inc.'), ('AZN','AstraZeneca PLC'), ('GSK','GSK plc'), ('HDB','HDFC Bank Limited'), ('ADBE','Adobe Inc.'), ('AXP','American Express Company'), ('VOD','Vodafone Group Public Limited Company'), ('BKNG','Booking Holdings Inc.'), ('ITUB','Itaú Unibanco Holding S.A.'), ('NFLX','Netflix, Inc.'), ('BLK','BlackRock, Inc.'), ('COST','Costco Wholesale Corporation'), ('SBUX','Starbucks Corporation')],
    2018: [('MSFT','Microsoft Corporation'), ('AAPL','Apple Inc.'), ('AMZN','Amazon.com, Inc.'), ('GOOGL','Alphabet Inc.'), ('BRK-B','Berkshire Hathaway Inc.'), ('META','Meta Platforms, Inc.'), ('BABA','Alibaba Group Holding Limited'), ('JNJ','Johnson & Johnson'), ('JPM','JPMorgan Chase & Co.'), ('V','Visa Inc.'), ('XOM','ExxonMobil Holdings Corporation'), ('WMT','Walmart Inc.'), ('PFE','Pfizer Inc.'), ('SHEL','Shell plc'), ('BAC','Bank of America Corporation'), ('UNH','UnitedHealth Group Incorporated'), ('VZ','Verizon Communications Inc.'), ('PG','The Procter & Gamble Company'), ('WFC','Wells Fargo & Company'), ('INTC','Intel Corporation'), ('CVX','Chevron Corporation'), ('T','AT&T Inc.'), ('KO','The Coca-Cola Company'), ('NVS','Novartis AG'), ('MRK','Merck & Co., Inc.'), ('CHL','China Mobile Limited'), ('MA','Mastercard Incorporated'), ('CSCO','Cisco Systems, Inc.'), ('HD','The Home Depot, Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('BA','The Boeing Company'), ('PTR','PetroChina Company Limited'), ('TM','Toyota Motor Corporation'), ('HSBC','HSBC Holdings plc'), ('DIS','The Walt Disney Company'), ('ORCL','Oracle Corporation'), ('UL','Unilever PLC'), ('PEP','PepsiCo, Inc.'), ('CMCSA','Comcast Corporation'), ('ABBV','AbbVie Inc.'), ('MCD',"McDonald's Corporation"), ('BUD','Anheuser-Busch InBev SA/NV'), ('TTE','TotalEnergies SE'), ('BHP','BHP Group Limited'), ('C','Citigroup Inc.'), ('ABT','Abbott Laboratories'), ('BP','BP p.l.c.'), ('AMGN','Amgen Inc.'), ('LLY','Eli Lilly and Company'), ('MDT','Medtronic plc'), ('DWDP','DowDuPont Inc.'), ('SAP','SAP SE'), ('NKE','NIKE, Inc.'), ('NFLX','Netflix, Inc.'), ('NVO','Novo Nordisk A/S'), ('MMM','3M Company'), ('ADBE','Adobe Inc.'), ('SNY','Sanofi'), ('CRM','Salesforce, Inc.'), ('PM','Philip Morris International Inc.'), ('AVGO','Broadcom Inc.'), ('IBM','International Business Machines Corporation'), ('UNP','Union Pacific Corporation'), ('PYPL','PayPal Holdings, Inc.'), ('RY','Royal Bank of Canada'), ('HON','Honeywell International Inc.'), ('AZN','AstraZeneca PLC'), ('DEO','Diageo plc'), ('GSK','GSK plc'), ('ACN','Accenture plc'), ('MO','Altria Group, Inc.'), ('TD','The Toronto-Dominion Bank'), ('TXN','Texas Instruments Incorporated'), ('FOXA','Twenty-First Century Fox, Inc.'), ('TMO','Thermo Fisher Scientific Inc.'), ('COST','Costco Wholesale Corporation'), ('HDB','HDFC Bank Limited'), ('ITUB','Itaú Unibanco Holding S.A.'), ('SNP','China Petroleum & Chemical Corporation (Sinopec)'), ('LIN','Linde plc'), ('RIO','Rio Tinto Group'), ('RTX','RTX Corporation'), ('PBR','Petróleo Brasileiro S.A. - Petrobras'), ('BMY','Bristol-Myers Squibb Company'), ('UPS','United Parcel Service, Inc.'), ('NEE','NextEra Energy, Inc.'), ('AXP','American Express Company'), ('NVDA','NVIDIA Corporation'), ('GILD','Gilead Sciences, Inc.'), ('SBUX','Starbucks Corporation'), ('BKNG','Booking Holdings Inc.'), ('BTI','British American Tobacco p.l.c.'), ('LFC','China Life Insurance Company Limited'), ('CAT','Caterpillar Inc.'), ('LMT','Lockheed Martin Corporation'), ('LOW',"Lowe's Companies, Inc."), ('USB','U.S. Bancorp'), ('DHR','Danaher Corporation'), ('COP','ConocoPhillips'), ('EQNR','Equinor ASA')],
    2019: [('AAPL','Apple Inc.'), ('MSFT','Microsoft Corporation'), ('GOOGL','Alphabet Inc.'), ('AMZN','Amazon.com, Inc.'), ('META','Meta Platforms, Inc.'), ('BRK-B','Berkshire Hathaway Inc.'), ('BABA','Alibaba Group Holding Limited'), ('JPM','JPMorgan Chase & Co.'), ('V','Visa Inc.'), ('JNJ','Johnson & Johnson'), ('WMT','Walmart Inc.'), ('BAC','Bank of America Corporation'), ('PG','The Procter & Gamble Company'), ('MA','Mastercard Incorporated'), ('XOM','ExxonMobil Holdings Corporation'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('T','AT&T Inc.'), ('UNH','UnitedHealth Group Incorporated'), ('DIS','The Walt Disney Company'), ('INTC','Intel Corporation'), ('VZ','Verizon Communications Inc.'), ('SHEL','Shell plc'), ('HD','The Home Depot, Inc.'), ('KO','The Coca-Cola Company'), ('MRK','Merck & Co., Inc.'), ('CVX','Chevron Corporation'), ('WFC','Wells Fargo & Company'), ('NVS','Novartis AG'), ('PFE','Pfizer Inc.'), ('CMCSA','Comcast Corporation'), ('CSCO','Cisco Systems, Inc.'), ('TM','Toyota Motor Corporation'), ('PEP','PepsiCo, Inc.'), ('BA','The Boeing Company'), ('C','Citigroup Inc.'), ('CHL','China Mobile Limited'), ('ORCL','Oracle Corporation'), ('UL','Unilever PLC'), ('BUD','Anheuser-Busch InBev SA/NV'), ('SAP','SAP SE'), ('ADBE','Adobe Inc.'), ('HSBC','HSBC Holdings plc'), ('NKE','NIKE, Inc.'), ('ABT','Abbott Laboratories'), ('MDT','Medtronic plc'), ('MCD',"McDonald's Corporation"), ('TTE','TotalEnergies SE'), ('PTR','PetroChina Company Limited'), ('CRM','Salesforce, Inc.'), ('NVDA','NVIDIA Corporation'), ('AMGN','Amgen Inc.'), ('NVO','Novo Nordisk A/S'), ('NFLX','Netflix, Inc.'), ('ACN','Accenture plc'), ('BHP','BHP Group Limited'), ('PM','Philip Morris International Inc.'), ('ABBV','AbbVie Inc.'), ('TMO','Thermo Fisher Scientific Inc.'), ('COST','Costco Wholesale Corporation'), ('AZN','AstraZeneca PLC'), ('RTX','RTX Corporation'), ('PYPL','PayPal Holdings, Inc.'), ('HON','Honeywell International Inc.'), ('BP','BP p.l.c.'), ('LLY','Eli Lilly and Company'), ('AVGO','Broadcom Inc.'), ('UNP','Union Pacific Corporation'), ('SNY','Sanofi'), ('LFC','China Life Insurance Company Limited'), ('ASML','ASML Holding N.V.'), ('TXN','Texas Instruments Incorporated'), ('IBM','International Business Machines Corporation'), ('NEE','NextEra Energy, Inc.'), ('GSK','GSK plc'), ('HDB','HDFC Bank Limited'), ('LIN','Linde plc'), ('RY','Royal Bank of Canada'), ('DHR','Danaher Corporation'), ('LMT','Lockheed Martin Corporation'), ('DEO','Diageo plc'), ('CHTR','Charter Communications, Inc.'), ('BMY','Bristol-Myers Squibb Company'), ('BTI','British American Tobacco p.l.c.'), ('PBR','Petróleo Brasileiro S.A. - Petrobras'), ('SBUX','Starbucks Corporation'), ('AXP','American Express Company'), ('AMT','American Tower Corporation'), ('TD','The Toronto-Dominion Bank'), ('MMM','3M Company'), ('QCOM','QUALCOMM Incorporated'), ('UPS','United Parcel Service, Inc.'), ('RIO','Rio Tinto Group'), ('GE','GE Aerospace'), ('CVS','CVS Health Corporation'), ('MO','Altria Group, Inc.'), ('USB','U.S. Bancorp'), ('LOW',"Lowe's Companies, Inc."), ('ITUB','Itaú Unibanco Holding S.A.'), ('BKNG','Booking Holdings Inc.'), ('SNP','China Petroleum & Chemical Corporation (Sinopec)')],
    2020: [('AAPL','Apple Inc.'), ('MSFT','Microsoft Corporation'), ('AMZN','Amazon.com, Inc.'), ('GOOGL','Alphabet Inc.'), ('META','Meta Platforms, Inc.'), ('TSLA','Tesla, Inc.'), ('BABA','Alibaba Group Holding Limited'), ('BRK-B','Berkshire Hathaway Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('V','Visa Inc.'), ('JNJ','Johnson & Johnson'), ('WMT','Walmart Inc.'), ('JPM','JPMorgan Chase & Co.'), ('MA','Mastercard Incorporated'), ('PG','The Procter & Gamble Company'), ('UNH','UnitedHealth Group Incorporated'), ('DIS','The Walt Disney Company'), ('NVDA','NVIDIA Corporation'), ('HD','The Home Depot, Inc.'), ('PYPL','PayPal Holdings, Inc.'), ('BAC','Bank of America Corporation'), ('VZ','Verizon Communications Inc.'), ('ADBE','Adobe Inc.'), ('CMCSA','Comcast Corporation'), ('NFLX','Netflix, Inc.'), ('KO','The Coca-Cola Company'), ('NKE','NIKE, Inc.'), ('NVS','Novartis AG'), ('TM','Toyota Motor Corporation'), ('PDD','PDD Holdings Inc.'), ('MRK','Merck & Co., Inc.'), ('PEP','PepsiCo, Inc.'), ('T','AT&T Inc.'), ('PFE','Pfizer Inc.'), ('INTC','Intel Corporation'), ('ASML','ASML Holding N.V.'), ('CRM','Salesforce, Inc.'), ('ABT','Abbott Laboratories'), ('ORCL','Oracle Corporation'), ('ABBV','AbbVie Inc.'), ('CSCO','Cisco Systems, Inc.'), ('TMO','Thermo Fisher Scientific Inc.'), ('AVGO','Broadcom Inc.'), ('XOM','ExxonMobil Holdings Corporation'), ('ACN','Accenture plc'), ('QCOM','QUALCOMM Incorporated'), ('TMUS','T-Mobile US, Inc.'), ('COST','Costco Wholesale Corporation'), ('BHP','BHP Group Limited'), ('NVO','Novo Nordisk A/S'), ('LLY','Eli Lilly and Company'), ('MCD',"McDonald's Corporation"), ('UL','Unilever PLC'), ('DHR','Danaher Corporation'), ('CVX','Chevron Corporation'), ('MDT','Medtronic plc'), ('SAP','SAP SE'), ('NEE','NextEra Energy, Inc.'), ('TXN','Texas Instruments Incorporated'), ('HON','Honeywell International Inc.'), ('UPS','United Parcel Service, Inc.'), ('BUD','Anheuser-Busch InBev SA/NV'), ('UNP','Union Pacific Corporation'), ('BMY','Bristol-Myers Squibb Company'), ('LFC','China Life Insurance Company Limited'), ('SHEL','Shell plc'), ('LIN','Linde plc'), ('SHOP','Shopify Inc.'), ('JD','JD.com, Inc.'), ('CHTR','Charter Communications, Inc.'), ('AMGN','Amgen Inc.'), ('HDB','HDFC Bank Limited'), ('AZN','AstraZeneca PLC'), ('PM','Philip Morris International Inc.'), ('C','Citigroup Inc.'), ('SBUX','Starbucks Corporation'), ('WFC','Wells Fargo & Company'), ('MS','Morgan Stanley'), ('SONY','Sony Group Corporation'), ('RIO','Rio Tinto Group'), ('SNY','Sanofi'), ('BA','The Boeing Company'), ('LOW',"Lowe's Companies, Inc."), ('CHL','China Mobile Limited'), ('RY','Royal Bank of Canada'), ('IBM','International Business Machines Corporation'), ('AMD','Advanced Micro Devices, Inc.'), ('BLK','BlackRock, Inc.'), ('PTR','PetroChina Company Limited'), ('TTE','TotalEnergies SE'), ('RTX','RTX Corporation'), ('NOW','ServiceNow, Inc.'), ('HSBC','HSBC Holdings plc'), ('TD','The Toronto-Dominion Bank'), ('DEO','Diageo plc'), ('MMM','3M Company'), ('ZM','Zoom Communications, Inc.'), ('INTU','Intuit Inc.'), ('AMT','American Tower Corporation'), ('SCHW','The Charles Schwab Corporation')],
    2021: [('AAPL','Apple Inc.'), ('MSFT','Microsoft Corporation'), ('GOOGL','Alphabet Inc.'), ('AMZN','Amazon.com, Inc.'), ('TSLA','Tesla, Inc.'), ('META','Meta Platforms, Inc.'), ('NVDA','NVIDIA Corporation'), ('BRK-B','Berkshire Hathaway Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('UNH','UnitedHealth Group Incorporated'), ('JPM','JPMorgan Chase & Co.'), ('V','Visa Inc.'), ('JNJ','Johnson & Johnson'), ('HD','The Home Depot, Inc.'), ('WMT','Walmart Inc.'), ('PG','The Procter & Gamble Company'), ('BAC','Bank of America Corporation'), ('MA','Mastercard Incorporated'), ('PFE','Pfizer Inc.'), ('ASML','ASML Holding N.V.'), ('BABA','Alibaba Group Holding Limited'), ('DIS','The Walt Disney Company'), ('AVGO','Broadcom Inc.'), ('ACN','Accenture plc'), ('ADBE','Adobe Inc.'), ('CSCO','Cisco Systems, Inc.'), ('NFLX','Netflix, Inc.'), ('LLY','Eli Lilly and Company'), ('NKE','NIKE, Inc.'), ('TMO','Thermo Fisher Scientific Inc.'), ('XOM','ExxonMobil Holdings Corporation'), ('NVO','Novo Nordisk A/S'), ('TM','Toyota Motor Corporation'), ('KO','The Coca-Cola Company'), ('COST','Costco Wholesale Corporation'), ('CRM','Salesforce, Inc.'), ('ABT','Abbott Laboratories'), ('PEP','PepsiCo, Inc.'), ('ABBV','AbbVie Inc.'), ('DHR','Danaher Corporation'), ('ORCL','Oracle Corporation'), ('CMCSA','Comcast Corporation'), ('CVX','Chevron Corporation'), ('PYPL','PayPal Holdings, Inc.'), ('VZ','Verizon Communications Inc.'), ('INTC','Intel Corporation'), ('QCOM','QUALCOMM Incorporated'), ('MCD',"McDonald's Corporation"), ('NVS','Novartis AG'), ('MRK','Merck & Co., Inc.'), ('WFC','Wells Fargo & Company'), ('UPS','United Parcel Service, Inc.'), ('NEE','NextEra Energy, Inc.'), ('INTU','Intuit Inc.'), ('LIN','Linde plc'), ('MS','Morgan Stanley'), ('T','AT&T Inc.'), ('AZN','AstraZeneca PLC'), ('LOW',"Lowe's Companies, Inc."), ('TXN','Texas Instruments Incorporated'), ('AMD','Advanced Micro Devices, Inc.'), ('SHOP','Shopify Inc.'), ('SHEL','Shell plc'), ('SAP','SAP SE'), ('UNP','Union Pacific Corporation'), ('SCHW','The Charles Schwab Corporation'), ('SONY','Sony Group Corporation'), ('BHP','BHP Group Limited'), ('RY','Royal Bank of Canada'), ('PM','Philip Morris International Inc.'), ('BX','Blackstone Inc.'), ('TMUS','T-Mobile US, Inc.'), ('HON','Honeywell International Inc.'), ('DEO','Diageo plc'), ('UL','Unilever PLC'), ('TD','The Toronto-Dominion Bank'), ('AMAT','Applied Materials, Inc.'), ('MDT','Medtronic plc'), ('BLK','BlackRock, Inc.'), ('BMY','Bristol-Myers Squibb Company'), ('SBUX','Starbucks Corporation'), ('CVS','CVS Health Corporation'), ('PTR','PetroChina Company Limited'), ('EL','The Estée Lauder Companies Inc.'), ('AMT','American Tower Corporation'), ('TTE','TotalEnergies SE'), ('NOW','ServiceNow, Inc.'), ('RTX','RTX Corporation'), ('ISRG','Intuitive Surgical, Inc.'), ('GS','The Goldman Sachs Group, Inc.'), ('AMGN','Amgen Inc.'), ('AXP','American Express Company'), ('SNY','Sanofi'), ('HSBC','HSBC Holdings plc'), ('PLD','Prologis, Inc.'), ('SE','Sea Limited'), ('BUD','Anheuser-Busch InBev SA/NV'), ('IBM','International Business Machines Corporation'), ('C','Citigroup Inc.'), ('HDB','HDFC Bank Limited')],
    2022: [('AAPL','Apple Inc.'), ('MSFT','Microsoft Corporation'), ('GOOGL','Alphabet Inc.'), ('AMZN','Amazon.com, Inc.'), ('BRK-B','Berkshire Hathaway Inc.'), ('UNH','UnitedHealth Group Incorporated'), ('JNJ','Johnson & Johnson'), ('XOM','ExxonMobil Holdings Corporation'), ('V','Visa Inc.'), ('JPM','JPMorgan Chase & Co.'), ('TSLA','Tesla, Inc.'), ('WMT','Walmart Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('NVDA','NVIDIA Corporation'), ('PG','The Procter & Gamble Company'), ('LLY','Eli Lilly and Company'), ('CVX','Chevron Corporation'), ('MA','Mastercard Incorporated'), ('HD','The Home Depot, Inc.'), ('META','Meta Platforms, Inc.'), ('NVO','Novo Nordisk A/S'), ('PFE','Pfizer Inc.'), ('ABBV','AbbVie Inc.'), ('MRK','Merck & Co., Inc.'), ('KO','The Coca-Cola Company'), ('BAC','Bank of America Corporation'), ('PEP','PepsiCo, Inc.'), ('AVGO','Broadcom Inc.'), ('BABA','Alibaba Group Holding Limited'), ('ORCL','Oracle Corporation'), ('SHEL','Shell plc'), ('ASML','ASML Holding N.V.'), ('TMO','Thermo Fisher Scientific Inc.'), ('AZN','AstraZeneca PLC'), ('COST','Costco Wholesale Corporation'), ('NVS','Novartis AG'), ('CSCO','Cisco Systems, Inc.'), ('DHR','Danaher Corporation'), ('MCD',"McDonald's Corporation"), ('ABT','Abbott Laboratories'), ('TM','Toyota Motor Corporation'), ('NKE','NIKE, Inc.'), ('ACN','Accenture plc'), ('TMUS','T-Mobile US, Inc.'), ('NEE','NextEra Energy, Inc.'), ('VZ','Verizon Communications Inc.'), ('TTE','TotalEnergies SE'), ('LIN','Linde plc'), ('DIS','The Walt Disney Company'), ('WFC','Wells Fargo & Company'), ('BHP','BHP Group Limited'), ('PM','Philip Morris International Inc.'), ('ADBE','Adobe Inc.'), ('SCHW','The Charles Schwab Corporation'), ('BMY','Bristol-Myers Squibb Company'), ('CMCSA','Comcast Corporation'), ('UPS','United Parcel Service, Inc.'), ('TXN','Texas Instruments Incorporated'), ('RTX','RTX Corporation'), ('COP','ConocoPhillips'), ('HON','Honeywell International Inc.'), ('MS','Morgan Stanley'), ('AMGN','Amgen Inc.'), ('CRM','Salesforce, Inc.'), ('NFLX','Netflix, Inc.'), ('T','AT&T Inc.'), ('RY','Royal Bank of Canada'), ('HSBC','HSBC Holdings plc'), ('UL','Unilever PLC'), ('DE','Deere & Company'), ('LMT','Lockheed Martin Corporation'), ('IBM','International Business Machines Corporation'), ('UNP','Union Pacific Corporation'), ('HDB','HDFC Bank Limited'), ('CAT','Caterpillar Inc.'), ('QCOM','QUALCOMM Incorporated'), ('ELV','Elevance Health, Inc.'), ('CVS','CVS Health Corporation'), ('SNY','Sanofi'), ('SAP','SAP SE'), ('BUD','Anheuser-Busch InBev SA/NV'), ('LOW',"Lowe's Companies, Inc."), ('TD','The Toronto-Dominion Bank'), ('GS','The Goldman Sachs Group, Inc.'), ('RIO','Rio Tinto Group'), ('EQNR','Equinor ASA'), ('SBUX','Starbucks Corporation'), ('BA','The Boeing Company'), ('DEO','Diageo plc'), ('AXP','American Express Company'), ('INTU','Intuit Inc.'), ('SPGI','S&P Global Inc.'), ('INTC','Intel Corporation'), ('BP','BP p.l.c.'), ('GILD','Gilead Sciences, Inc.'), ('BLK','BlackRock, Inc.'), ('AMD','Advanced Micro Devices, Inc.'), ('PLD','Prologis, Inc.'), ('MDT','Medtronic plc'), ('PDD','PDD Holdings Inc.')],
    2023: [('AAPL','Apple Inc.'), ('MSFT','Microsoft Corporation'), ('GOOGL','Alphabet Inc.'), ('AMZN','Amazon.com, Inc.'), ('NVDA','NVIDIA Corporation'), ('META','Meta Platforms, Inc.'), ('TSLA','Tesla, Inc.'), ('BRK-B','Berkshire Hathaway Inc.'), ('LLY','Eli Lilly and Company'), ('V','Visa Inc.'), ('AVGO','Broadcom Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('JPM','JPMorgan Chase & Co.'), ('UNH','UnitedHealth Group Incorporated'), ('NVO','Novo Nordisk A/S'), ('WMT','Walmart Inc.'), ('MA','Mastercard Incorporated'), ('XOM','ExxonMobil Holdings Corporation'), ('JNJ','Johnson & Johnson'), ('PG','The Procter & Gamble Company'), ('HD','The Home Depot, Inc.'), ('ASML','ASML Holding N.V.'), ('COST','Costco Wholesale Corporation'), ('ORCL','Oracle Corporation'), ('CVX','Chevron Corporation'), ('MRK','Merck & Co., Inc.'), ('ABBV','AbbVie Inc.'), ('ADBE','Adobe Inc.'), ('BAC','Bank of America Corporation'), ('KO','The Coca-Cola Company'), ('CRM','Salesforce, Inc.'), ('TM','Toyota Motor Corporation'), ('AMD','Advanced Micro Devices, Inc.'), ('ACN','Accenture plc'), ('PEP','PepsiCo, Inc.'), ('SHEL','Shell plc'), ('MCD',"McDonald's Corporation"), ('NFLX','Netflix, Inc.'), ('INTC','Intel Corporation'), ('AZN','AstraZeneca PLC'), ('NVS','Novartis AG'), ('CSCO','Cisco Systems, Inc.'), ('TMO','Thermo Fisher Scientific Inc.'), ('PDD','PDD Holdings Inc.'), ('LIN','Linde plc'), ('BABA','Alibaba Group Holding Limited'), ('ABT','Abbott Laboratories'), ('TMUS','T-Mobile US, Inc.'), ('SAP','SAP SE'), ('WFC','Wells Fargo & Company'), ('CMCSA','Comcast Corporation'), ('INTU','Intuit Inc.'), ('BHP','BHP Group Limited'), ('DHR','Danaher Corporation'), ('DIS','The Walt Disney Company'), ('NKE','NIKE, Inc.'), ('HSBC','HSBC Holdings plc'), ('PFE','Pfizer Inc.'), ('TTE','TotalEnergies SE'), ('QCOM','QUALCOMM Incorporated'), ('VZ','Verizon Communications Inc.'), ('BA','The Boeing Company'), ('TXN','Texas Instruments Incorporated'), ('AMGN','Amgen Inc.'), ('MS','Morgan Stanley'), ('BX','Blackstone Inc.'), ('CAT','Caterpillar Inc.'), ('UNP','Union Pacific Corporation'), ('IBM','International Business Machines Corporation'), ('PM','Philip Morris International Inc.'), ('NOW','ServiceNow, Inc.'), ('RY','Royal Bank of Canada'), ('SPGI','S&P Global Inc.'), ('GE','GE Aerospace'), ('HON','Honeywell International Inc.'), ('COP','ConocoPhillips'), ('AXP','American Express Company'), ('AMAT','Applied Materials, Inc.'), ('UPS','United Parcel Service, Inc.'), ('BUD','Anheuser-Busch InBev SA/NV'), ('LOW',"Lowe's Companies, Inc."), ('UBER','Uber Technologies, Inc.'), ('GS','The Goldman Sachs Group, Inc.'), ('SCHW','The Charles Schwab Corporation'), ('HDB','HDFC Bank Limited'), ('NEE','NextEra Energy, Inc.'), ('SNY','Sanofi'), ('BKNG','Booking Holdings Inc.'), ('PLD','Prologis, Inc.'), ('UL','Unilever PLC'), ('RIO','Rio Tinto Group'), ('RTX','RTX Corporation'), ('BLK','BlackRock, Inc.'), ('T','AT&T Inc.'), ('ISRG','Intuitive Surgical, Inc.'), ('SONY','Sony Group Corporation'), ('TD','The Toronto-Dominion Bank'), ('SYK','Stryker Corporation'), ('LMT','Lockheed Martin Corporation'), ('DE','Deere & Company')],
    2024: [('AAPL','Apple Inc.'), ('NVDA','NVIDIA Corporation'), ('MSFT','Microsoft Corporation'), ('GOOGL','Alphabet Inc.'), ('AMZN','Amazon.com, Inc.'), ('META','Meta Platforms, Inc.'), ('TSLA','Tesla, Inc.'), ('AVGO','Broadcom Inc.'), ('BRK-B','Berkshire Hathaway Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('LLY','Eli Lilly and Company'), ('WMT','Walmart Inc.'), ('JPM','JPMorgan Chase & Co.'), ('V','Visa Inc.'), ('MA','Mastercard Incorporated'), ('XOM','ExxonMobil Holdings Corporation'), ('ORCL','Oracle Corporation'), ('UNH','UnitedHealth Group Incorporated'), ('COST','Costco Wholesale Corporation'), ('PG','The Procter & Gamble Company'), ('NVO','Novo Nordisk A/S'), ('HD','The Home Depot, Inc.'), ('NFLX','Netflix, Inc.'), ('JNJ','Johnson & Johnson'), ('BAC','Bank of America Corporation'), ('CRM','Salesforce, Inc.'), ('ABBV','AbbVie Inc.'), ('SAP','SAP SE'), ('ASML','ASML Holding N.V.'), ('KO','The Coca-Cola Company'), ('CVX','Chevron Corporation'), ('TMUS','T-Mobile US, Inc.'), ('TM','Toyota Motor Corporation'), ('MRK','Merck & Co., Inc.'), ('ACN','Accenture plc'), ('CSCO','Cisco Systems, Inc.'), ('WFC','Wells Fargo & Company'), ('NOW','ServiceNow, Inc.'), ('AXP','American Express Company'), ('PEP','PepsiCo, Inc.'), ('MCD',"McDonald's Corporation"), ('BX','Blackstone Inc.'), ('IBM','International Business Machines Corporation'), ('SHEL','Shell plc'), ('AZN','AstraZeneca PLC'), ('MS','Morgan Stanley'), ('DIS','The Walt Disney Company'), ('LIN','Linde plc'), ('TMO','Thermo Fisher Scientific Inc.'), ('BABA','Alibaba Group Holding Limited'), ('ABT','Abbott Laboratories'), ('AMD','Advanced Micro Devices, Inc.'), ('ADBE','Adobe Inc.'), ('NVS','Novartis AG'), ('HSBC','HSBC Holdings plc'), ('PM','Philip Morris International Inc.'), ('ISRG','Intuitive Surgical, Inc.'), ('GE','GE Aerospace'), ('GS','The Goldman Sachs Group, Inc.'), ('INTU','Intuit Inc.'), ('CAT','Caterpillar Inc.'), ('PLTR','Palantir Technologies Inc.'), ('TXN','Texas Instruments Incorporated'), ('QCOM','QUALCOMM Incorporated'), ('RY','Royal Bank of Canada'), ('VZ','Verizon Communications Inc.'), ('DHR','Danaher Corporation'), ('BKNG','Booking Holdings Inc.'), ('T','AT&T Inc.'), ('HDB','HDFC Bank Limited'), ('BLK','BlackRock, Inc.'), ('SPGI','S&P Global Inc.'), ('RTX','RTX Corporation'), ('PFE','Pfizer Inc.'), ('NEE','NextEra Energy, Inc.'), ('HON','Honeywell International Inc.'), ('MUFG','Mitsubishi UFJ Financial Group, Inc.'), ('CMCSA','Comcast Corporation'), ('UL','Unilever PLC'), ('PGR','The Progressive Corporation'), ('AMGN','Amgen Inc.'), ('LOW',"Lowe's Companies, Inc."), ('ANET','Arista Networks, Inc.'), ('UNP','Union Pacific Corporation'), ('SHOP','Shopify Inc.'), ('SYK','Stryker Corporation'), ('TJX','The TJX Companies, Inc.'), ('SCHW','The Charles Schwab Corporation'), ('PDD','PDD Holdings Inc.'), ('C','Citigroup Inc.'), ('AMAT','Applied Materials, Inc.'), ('BSX','Boston Scientific Corporation'), ('KKR','KKR & Co. Inc.'), ('ETN','Eaton Corporation plc'), ('TTE','TotalEnergies SE'), ('ARM','Arm Holdings plc'), ('SONY','Sony Group Corporation'), ('UBER','Uber Technologies, Inc.'), ('BHP','BHP Group Limited'), ('SNY','Sanofi')],
    2025: [('NVDA','NVIDIA Corporation'), ('AAPL','Apple Inc.'), ('GOOGL','Alphabet Inc.'), ('MSFT','Microsoft Corporation'), ('AMZN','Amazon.com, Inc.'), ('META','Meta Platforms, Inc.'), ('AVGO','Broadcom Inc.'), ('TSLA','Tesla, Inc.'), ('TSM','Taiwan Semiconductor Manufacturing Company Limited'), ('BRK-B','Berkshire Hathaway Inc.'), ('LLY','Eli Lilly and Company'), ('WMT','Walmart Inc.'), ('JPM','JPMorgan Chase & Co.'), ('V','Visa Inc.'), ('ORCL','Oracle Corporation'), ('MA','Mastercard Incorporated'), ('XOM','ExxonMobil Holdings Corporation'), ('JNJ','Johnson & Johnson'), ('PLTR','Palantir Technologies Inc.'), ('ASML','ASML Holding N.V.'), ('ABBV','AbbVie Inc.'), ('BAC','Bank of America Corporation'), ('NFLX','Netflix, Inc.'), ('COST','Costco Wholesale Corporation'), ('AMD','Advanced Micro Devices, Inc.'), ('HD','The Home Depot, Inc.'), ('BABA','Alibaba Group Holding Limited'), ('PG','The Procter & Gamble Company'), ('GE','GE Aerospace'), ('MU','Micron Technology, Inc.'), ('CVX','Chevron Corporation'), ('CSCO','Cisco Systems, Inc.'), ('KO','The Coca-Cola Company'), ('UNH','UnitedHealth Group Incorporated'), ('WFC','Wells Fargo & Company'), ('AZN','AstraZeneca PLC'), ('SAP','SAP SE'), ('HSBC','HSBC Holdings plc'), ('MS','Morgan Stanley'), ('TM','Toyota Motor Corporation'), ('IBM','International Business Machines Corporation'), ('CAT','Caterpillar Inc.'), ('NVS','Novartis AG'), ('GS','The Goldman Sachs Group, Inc.'), ('MRK','Merck & Co., Inc.'), ('AXP','American Express Company'), ('PM','Philip Morris International Inc.'), ('CRM','Salesforce, Inc.'), ('RTX','RTX Corporation'), ('RY','Royal Bank of Canada'), ('APP','AppLovin Corporation'), ('TMUS','T-Mobile US, Inc.'), ('NVO','Novo Nordisk A/S'), ('SHEL','Shell plc'), ('ABT','Abbott Laboratories'), ('TMO','Thermo Fisher Scientific Inc.'), ('MCD',"McDonald's Corporation"), ('LRCX','Lam Research Corporation'), ('SHOP','Shopify Inc.'), ('C','Citigroup Inc.'), ('AMAT','Applied Materials, Inc.'), ('DIS','The Walt Disney Company'), ('ISRG','Intuitive Surgical, Inc.'), ('LIN','Linde plc'), ('PEP','PepsiCo, Inc.'), ('MUFG','Mitsubishi UFJ Financial Group, Inc.'), ('HDB','HDFC Bank Limited'), ('BX','Blackstone Inc.'), ('INTU','Intuit Inc.'), ('QCOM','QUALCOMM Incorporated'), ('SAN','Banco Santander, S.A.'), ('SCHW','The Charles Schwab Corporation'), ('GEV','GE Vernova Inc.'), ('ACN','Accenture plc'), ('AMGN','Amgen Inc.'), ('T','AT&T Inc.'), ('INTC','Intel Corporation'), ('BKNG','Booking Holdings Inc.'), ('VZ','Verizon Communications Inc.'), ('TJX','The TJX Companies, Inc.'), ('UBER','Uber Technologies, Inc.'), ('NEE','NextEra Energy, Inc.'), ('BLK','BlackRock, Inc.'), ('APH','Amphenol Corporation'), ('BA','The Boeing Company'), ('ANET','Arista Networks, Inc.'), ('DHR','Danaher Corporation'), ('UL','Unilever PLC'), ('KLAC','KLA Corporation'), ('NOW','ServiceNow, Inc.'), ('TD','The Toronto-Dominion Bank'), ('PDD','PDD Holdings Inc.'), ('SPGI','S&P Global Inc.'), ('TXN','Texas Instruments Incorporated'), ('COF','Capital One Financial Corporation'), ('BHP','BHP Group Limited'), ('SONY','Sony Group Corporation'), ('GILD','Gilead Sciences, Inc.'), ('UBS','UBS Group AG'), ('ADBE','Adobe Inc.')],
}

def pit_kr_display_name(code, latest_name):
    """국내 PIT 종목 표시명: 명칭 변경·동일 명칭 재사용 때문에 코드 병기."""
    return f"{latest_name}({code})"

PIT_UNIVERSE_CAPTION = (
    "반월 시점 모집단(매월 월중·월말 시총 상위 국내100+해외100으로 "
    "반월마다 교체, 선정일 이전 가장 최근 스냅샷만 사용)이라 현재 "
    "유니버스를 과거에 적용하던 생존 편향과 연말 모집단을 1년 내내 "
    "쓰던 낡은 모집단 문제가 크게 줄었습니다. 다만 해외 모집단은 "
    "후보 풀 기반이라 풀에 없던 종목의 월중 진입을 놓칠 수 있고, "
    "해외 시총 시리즈는 2019년까지 월별 포인트라 월중 스냅샷에 "
    "전월말 값이 쓰이며, 상장폐지·피인수 종목은 마지막 종가까지만 "
    "반영하고 합병 대가는 미반영이라 편향이 완전히 사라진 것은 "
    "아닙니다. 연말 모집단 방식(2026-12-28 v20/v21) 수치와는 "
    "모집단이 달라 직접 비교할 수 없습니다.")
PIT_UNIVERSE_SHORT = "반월 시점 모집단(월중·월말 시총 상위 국내100+해외100)"
_PIT_SNAPSHOT_CACHE = {}

def _pit_snapshot_frame():
    """반월 모집단 CSV 로딩(프로세스 내 캐시). 없으면 None."""
    if "frame" in _PIT_SNAPSHOT_CACHE:
        return _PIT_SNAPSHOT_CACHE["frame"]
    import os
    frame = None
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "pit_semi_monthly_universe.csv")
        frame = pd.read_csv(path, dtype={"code": str},
                            parse_dates=["snapshot_date"])
        frame["code"] = frame["code"].astype(str)
        if frame.empty or frame["snapshot_date"].nunique() < 24:
            frame = None
    except Exception:
        frame = None
    _PIT_SNAPSHOT_CACHE["frame"] = frame
    return frame

def pit_backtest_universe():
    """반월 PIT 모집단 -> (표시명 합집합, fetch 맵, 시장 맵, 스냅샷 목록).

    스냅샷 목록은 [(스냅샷일, 표시명 집합, 라벨)] 날짜순이며,
    선정에는 선정일 이하 가장 최근 스냅샷만 쓴다. 국내 표시명은
    최신 명칭+코드, fetch 이름은 코드.KS/.KQ 양쪽 후보(시장 이전
    종목은 현재 접미사에 전 기간 히스토리가 있다). 해외 표시명은
    티커 그대로다(FI는 야후 표기 FISV로 조회). CSV가 없으면
    기존 연말 모집단으로 폴백한다."""
    frame = _pit_snapshot_frame()
    if frame is None:
        latest_name, latest_market = {}, {}
        for _y in sorted(PIT_KR_MEMBERS):
            for _code, _name, _mkt in PIT_KR_MEMBERS[_y]:
                latest_name[_code] = _name
                latest_market[_code] = _mkt
        universe, fetch_map, market_map, snapshots = [], {}, {}, []
        for _y in sorted(PIT_SNAPSHOT_META):
            _members = set()
            for _code, _name, _mkt in PIT_KR_MEMBERS[_y]:
                _disp = pit_kr_display_name(_code, latest_name[_code])
                _members.add(_disp)
                if _disp not in fetch_map:
                    _first = ".KS" if latest_market[_code] == "KOSPI" else ".KQ"
                    _second = ".KQ" if _first == ".KS" else ".KS"
                    fetch_map[_disp] = [f"{_code}{_first}", f"{_code}{_second}"]
                    market_map[_disp] = "한국"
                    universe.append(_disp)
            for _ticker, _cname in PIT_US_MEMBERS[_y]:
                _members.add(_ticker)
                if _ticker not in fetch_map:
                    fetch_map[_ticker] = [_ticker]
                    market_map[_ticker] = "미국"
                    universe.append(_ticker)
            snapshots.append((pd.Timestamp(_y + 1, 1, 1), _members,
                              f"{_y}년말 국내100+해외100"))
        return universe, fetch_map, market_map, snapshots
    frame = frame.sort_values(["snapshot_date", "market", "rank"])
    kr = frame[frame["market"] == "KR"]
    latest_name = kr.groupby("code")["name"].last().to_dict()
    universe, fetch_map, market_map, snapshots = [], {}, {}, []
    for _date, _g in frame.groupby("snapshot_date"):
        _members = set()
        for _r in _g.itertuples():
            if _r.market == "KR":
                _disp = pit_kr_display_name(
                    _r.code, latest_name.get(_r.code, _r.name))
                if _disp not in fetch_map:
                    fetch_map[_disp] = [f"{_r.code}.KS", f"{_r.code}.KQ"]
                    market_map[_disp] = "한국"
                    universe.append(_disp)
            else:
                _disp = _r.code
                if _disp not in fetch_map:
                    fetch_map[_disp] = ["FISV" if _disp == "FI" else _disp]
                    market_map[_disp] = "미국"
                    universe.append(_disp)
            _members.add(_disp)
        snapshots.append((pd.Timestamp(_date), _members,
                          f"{pd.Timestamp(_date).date()} 반월 국내100+해외100"))
    return universe, fetch_map, market_map, snapshots

def pit_universe_rows():
    """모집단 요약 행 (추천종목 탭 표시용): 연도별 12월말 스냅샷."""
    frame = _pit_snapshot_frame()
    if frame is None:
        rows = []
        for _y in sorted(PIT_SNAPSHOT_META):
            _asof, _kr_cut, _us_cut = PIT_SNAPSHOT_META[_y]
            rows.append({
                "스냅샷 기준일": f"{_y}년말 ({_asof})",
                "국내 100위": PIT_KR_MEMBERS[_y][-1][1],
                "국내 컷오프 시총": f"{_kr_cut / 1e12:.2f}조원",
                "해외 100위": PIT_US_MEMBERS[_y][-1][0],
                "해외 컷오프 시총": f"${_us_cut / 1e9:.1f}B",
                "모집단 종목 수": len(PIT_KR_MEMBERS[_y]) + len(PIT_US_MEMBERS[_y]),
            })
        return rows
    rows = []
    dec = frame[(frame["snapshot_date"].dt.month == 12)
                & (frame["snapshot_date"].dt.day >= 28)]
    for _date, _g in dec.groupby("snapshot_date"):
        _kr = _g[_g["market"] == "KR"].sort_values("rank")
        _us = _g[_g["market"] == "US"].sort_values("rank")
        if _kr.empty or _us.empty:
            continue
        rows.append({
            "스냅샷 기준일": f"{pd.Timestamp(_date).date()} (12월말)",
            "국내 100위": _kr.iloc[-1]["name"],
            "국내 컷오프 시총": f"{_kr.iloc[-1]['mcap'] / 1e6:.2f}조원",  # mcap은 백만원 단위
            "해외 100위": _us.iloc[-1]["code"],
            "해외 컷오프 시총": f"${_us.iloc[-1]['mcap'] / 1e3:.1f}B",  # mcap은 백만달러 단위
            "모집단 종목 수": len(_g),
        })
    return rows


THEME_MAP = {
    "AI/반도체": ["NVDA", "TSM", "AVGO", "ASML", "AMD", "QCOM", "삼성전자", "SK하이닉스", "한미반도체"],
    "빅테크": ["AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA"],
    "바이오": ["LLY", "NVO", "JNJ", "PFE", "MRK", "삼성바이오로직스", "셀트리온", "알테오젠", "유한양행"],
    "금융": ["JPM", "BAC", "GS", "MS", "KB금융", "신한지주", "하나금융지주", "메리츠금융지주"],
    "자동차": ["현대차", "기아", "현대모비스", "TSLA", "GM", "F", "TM"],
    "2차전지": ["LG에너지솔루션", "삼성SDI", "포스코퓨처엠", "에코프로비엠", "ALB", "TSLA"],
    "조선·방산": ["HD현대중공업", "한화오션", "한화에어로스페이스", "삼성중공업", "LMT", "RTX"],
    "에너지·소재": ["XOM", "CVX", "S-Oil", "POSCO홀딩스", "고려아연", "FCX"],
    "플랫폼·게임": ["NAVER", "카카오", "크래프톤", "엔씨소프트", "넷마블", "NFLX"],
    "소비·유통": ["WMT", "COST", "AMZN", "이마트", "신세계", "현대백화점"],
    "직접입력": [],
}

MACRO_DICT = {
    "필라델피아 반도체 지수": {"ticker": "^SOX", "source": "yf"},
    "대만 가권 지수 (TSMC 중심)": {"ticker": "^TWII", "source": "yf"},
    "WTI 원유 선물": {"ticker": "CL=F", "source": "yf"},
    # 데일리 지수용 WTI 현물: CL=F 야후 선물 종가가 클라우드에서 2.94처럼
    # 잘못된 레벨로 들어온 사례가 있어, 데일리 "오늘 시장 한눈에"는 FRED
    # 현물가(DCOILWTICO)를 쓴다. 레짐·매크로 분석은 변화율 기반이라 CL=F 유지.
    "WTI 원유 현물": {"ticker": "FRED:DCOILWTICO", "source": "fdr"},
    "브렌트유 선물 (Brent)": {"ticker": "BZ=F", "source": "yf"},
    "구리 선물 (Copper)": {"ticker": "HG=F", "source": "yf"},
    "금 선물 (Gold)": {"ticker": "GC=F", "source": "yf"},
    "은 선물 (Silver)": {"ticker": "SI=F", "source": "yf"},
    "천연가스 선물 (Natural Gas)": {"ticker": "NG=F", "source": "yf"},
    "미국 10년물 국채금리": {"ticker": "FRED:DGS10", "source": "fdr"},
    "미국 2년물 국채금리": {"ticker": "FRED:DGS2", "source": "fdr"},
    "미국 10Y-2Y 장단기 금리차": {"ticker": "FRED:T10Y2Y", "source": "fdr"},
    "한국 3년물 국채금리": {"ticker": "FRED:IRLTLT01KRM156N", "source": "fdr"},
    "미국 하이일드 스프레드": {"ticker": "FRED:BAMLH0A0HYM2", "source": "fdr"},
    "MOVE 인덱스 (채권 변동성)": {"ticker": "^MOVE", "source": "yf"},
    "미국 소비자물가지수 (CPI)": {"ticker": "FRED:CPIAUCSL", "source": "fdr"},
    "미국 근원 PCE 물가지수": {"ticker": "FRED:PCEPILFE", "source": "fdr"},
    "미국 생산자물가지수 (PPI)": {"ticker": "FRED:PPIACO", "source": "fdr"},
    "5년 기대인플레이션": {"ticker": "FRED:T5YIFR", "source": "fdr"},
    "미국 신규 실업수당 청구건수": {"ticker": "FRED:ICSA", "source": "fdr"},
    "달러 인덱스 (DXY)": {"ticker": "DX-Y.NYB", "source": "yf"},
    "원/달러 환율": {"ticker": "USD/KRW", "source": "fdr"},
    "VIX (공포지수)": {"ticker": "^VIX", "source": "yf"},
    "비트코인 (BTC)": {"ticker": "BTC-USD", "source": "yf"},
}

# ============================================================
# 2. 헬퍼 함수
# ============================================================
@st.cache_data(ttl=3600, show_spinner=False)
def load_krx_data():
    if fdr is None:
        return pd.DataFrame(columns=["Name", "Code", "Market"])
    try:
        return fdr.StockListing("KRX")
    except Exception:
        return pd.DataFrame(columns=["Name", "Code", "Market"])

def needs_krx_lookup(name_or_ticker: str) -> bool:
    """한글 종목명처럼 KRX 상장 목록 조회가 필요한 경우에만 True.
    영문 티커(NVDA, 069500.KS 등)는 목록 조회 없이 그대로 쓴다.
    예전에는 앱 시작 시 KRX 전체 목록(FDR StockListing)을 무조건 내려받아
    첫 로딩을 잡아먹었다."""
    s = str(name_or_ticker)
    return any("\uac00" <= ch <= "\ud7a3" for ch in s)

def _get_krx_df():
    """KRX 상장 목록(1시간 캐시). 한글 종목명이 나올 때만 처음 불러온다."""
    return load_krx_data()

# 한국 대형주 종목코드(하드코드 폴백): KRX 상장 목록(FDR StockListing) 조회가
# 해외 서버에서 막히면 한글 종목명을 야후 티커로 바꿀 수 없어 조회가 전멸한다.
# 데일리·스크리너에서 쓰는 주요 종목은 코드가 고정돼 있어 목록 없이도 조회된다.
KR_CODE_MAP = {
    "삼성전자": "005930.KS", "SK하이닉스": "000660.KS", "현대차": "005380.KS",
    "기아": "000270.KS", "NAVER": "035420.KS", "카카오": "035720.KS",
    "LG에너지솔루션": "373220.KS", "삼성바이오로직스": "207940.KS",
    "셀트리온": "068270.KS", "KB금융": "105560.KS",
    "한화에어로스페이스": "012450.KS", "HD현대중공업": "329180.KS",
    "POSCO홀딩스": "005490.KS", "삼성전기": "009150.KS", "LG화학": "051910.KS",
    "S-Oil": "010950.KS", "삼성생명": "032830.KS",
    # 테마 피어(THEME_MAP) 한국 종목: 맵에 없으면 KRX 목록 조회가 막힌
    # 클라우드에서 한글명이 그대로 야후에 넘어가 조회가 실패한다.
    # 한미반도체가 밸류에이션 표에서 계속 제외되던(8/9) 원인이 이것이었다.
    # 아래 코드는 2026-12-12 야후 차트 API 실조회로 거래소·통화까지 확인함.
    "한미반도체": "042700.KS", "알테오젠": "196170.KQ", "유한양행": "000100.KS",
    "신한지주": "055550.KS", "하나금융지주": "086790.KS", "메리츠금융지주": "138040.KS",
    "현대모비스": "012330.KS", "삼성SDI": "006400.KS", "포스코퓨처엠": "003670.KS",
    "에코프로비엠": "247540.KQ", "한화오션": "042660.KS", "삼성중공업": "010140.KS",
    "고려아연": "010130.KS", "크래프톤": "259960.KS", "엔씨소프트": "036570.KS",
    "넷마블": "251270.KS", "이마트": "139480.KS", "신세계": "004170.KS",
    "현대백화점": "069960.KS",
    # 스크리너 한국 대형주(TOP_KR_100_NAMES) 나머지 전 종목: 맵에 없으면
    # KRX 목록 조회가 막힌 클라우드에서 한글명이 그대로 야후에 넘어가
    # 조회가 실패한다(97종목 중 63개가 그 상태였다). 아래 코드는
    # 2026-12-12 네이버 금융 자동완성 API 실조회로 이름·거래소를 확인함.
    # 사명 변경 반영: 금호석유->금호석유화학, 제이콘텐트리->콘텐트리중앙,
    # 제이와이피엔터->JYP Ent. 현대중공업은 HD현대중공업과 같은 종목이라
    # 목록에서 중복 제거했다.
    "삼성물산": "028260.KS",
    "카카오뱅크": "323410.KS",
    "LG전자": "066570.KS",
    "한국전력": "015760.KS",
    "SK이노베이션": "096770.KS",
    "HMM": "011200.KS",
    "우리금융지주": "316140.KS",
    "기업은행": "024110.KS",
    "삼성화재": "000810.KS",
    "KT&G": "033780.KS",
    "두산에너빌리티": "034020.KS",
    "대한항공": "003490.KS",
    "KT": "030200.KS",
    "KT(국내)": "030200.KS",
    "SK": "034730.KS",
    "에코프로": "086520.KQ",
    "아모레퍼시픽": "090430.KS",
    "삼성에스디에스": "018260.KS",
    "현대글로비스": "086280.KS",
    "LG생활건강": "051900.KS",
    "한온시스템": "018880.KS",
    "현대건설": "000720.KS",
    "LG": "003550.KS",
    "두산밥캣": "241560.KS",
    "금양": "001570.KS",
    "한화솔루션": "009830.KS",
    "현대제철": "004020.KS",
    "코웨이": "021240.KS",
    "강원랜드": "035250.KS",
    "HPSP": "403870.KQ",
    "롯데지주": "004990.KS",
    "삼성증권": "016360.KS",
    "카카오페이": "377300.KS",
    "한국금융지주": "071050.KS",
    "한미약품": "128940.KS",
    "한국타이어앤테크놀로지": "161390.KS",
    "SK아이이테크놀로지": "361610.KS",
    "SK스퀘어": "402340.KS",
    "오리온": "271560.KS",
    "미래에셋증권": "006800.KS",
    "DB손해보험": "005830.KS",
    "한진칼": "180640.KS",
    "팬오션": "028670.KS",
    "GS": "078930.KS",
    "GS(국내)": "078930.KS",
    "한국가스공사": "036460.KS",
    "포스코인터내셔널": "047050.KS",
    "두산": "000150.KS",
    "호텔신라": "008770.KS",
    "LS": "006260.KS",
    "GS건설": "006360.KS",
    "대한유화": "006650.KS",
    "HD현대": "267250.KS",
    "한국앤컴퍼니": "000240.KS",
    "롯데쇼핑": "023530.KS",
    "CJ제일제당": "097950.KS",
    "한화": "000880.KS",
    "금호석유화학": "011780.KS",
    "SK바이오사이언스": "302440.KS",
    "SK바이오팜": "326030.KS",
    "에스원": "012750.KS",
    "콘텐트리중앙": "036420.KS",
    "JYP Ent.": "035900.KQ",
    "에스엠": "041510.KQ",
    # 2026-12-17 시총 상위 100 스냅샷에서 새로 들어온 종목 코드
    "LS ELECTRIC": "010120.KS",
    "효성중공업": "298040.KS",
    "HD현대일렉트릭": "267260.KS",
    "HD한국조선해양": "009540.KS",
    "SK텔레콤": "017670.KS",
    "삼성E&A": "028050.KS",
    "한화시스템": "272210.KS",
    "현대오토에버": "307950.KS",
    "에이피알": "278470.KS",
    "레인보우로보틱스": "277810.KQ",
    "한국항공우주": "047810.KS",
    "LG씨엔에스": "064400.KS",
    "HD현대마린솔루션": "443060.KS",
    "삼양식품": "003230.KS",
    "삼성에피스홀딩스": "0126Z0.KS",
    "NH투자증권": "005940.KS",
    "LIG디펜스앤에어로스페이스": "079550.KS",
    "LG이노텍": "011070.KS",
    "하이브": "352820.KS",
    "현대로템": "064350.KS",
    "주성엔지니어링": "036930.KQ",
    "가온전선": "000500.KS",
    "LG유플러스": "032640.KS",
    "키움증권": "039490.KS",
    "이수페타시스": "007660.KS",
    "삼성카드": "029780.KS",
    "삼천당제약": "000250.KQ",
    "대우건설": "047040.KS",
    "맥쿼리인프라": "088980.KS",
}

def get_yf_ticker(name_or_ticker: str) -> str:
    if str(name_or_ticker) in KR_CODE_MAP:
        return KR_CODE_MAP[str(name_or_ticker)]
    if needs_krx_lookup(name_or_ticker):
        krx_df = _get_krx_df()
        if not krx_df.empty and name_or_ticker in krx_df["Name"].values:
            row = krx_df[krx_df["Name"] == name_or_ticker].iloc[0]
            return f"{row['Code']}.KS" if row["Market"] in ["KOSPI", "KOSPI200"] else f"{row['Code']}.KQ"
    return str(name_or_ticker).upper()

def find_theme_and_peers(target: str):
    for theme, peers in THEME_MAP.items():
        if target.upper() in [p.upper() for p in peers] or target in peers:
            return theme, ", ".join([p for p in peers if p.upper() != target.upper() and p != target])
    return "직접입력", ""

def normalize_start_date(start_date) -> str:
    """조회 시작일을 'YYYY-MM-DD' 날짜 문자열로 정규화한다.

    호출 측은 pd.Timestamp.now() - Timedelta(days=N)처럼 시각·마이크로초까지
    붙은 값을 넘긴다. 그 값을 그대로 st.cache_data 키로 쓰면 실행할 때마다
    키가 달라져 30분 캐시가 사실상 한 번도 맞지 않고 매번 다시 다운로드한다.
    날짜 단위로 잘라 같은 날 같은 기간 조회는 캐시를 공유하게 한다."""
    return pd.Timestamp(start_date).strftime("%Y-%m-%d")

def fetch_data(name_or_ticker: str, start_date):
    """종목명/티커/매크로 이름 -> OHLCV DataFrame (실패 시 None).
    시작일을 날짜로 정규화해 캐시 키가 실행마다 달라지지 않게 한다."""
    return _fetch_data_cached(name_or_ticker, normalize_start_date(start_date))

def _normalize_ohlcv(df):
    """다운로드 결과 -> Close 열이 있는 정렬된 OHLCV (실패 시 None)."""
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.loc[:, ~df.columns.duplicated()]
    if "Close" not in df.columns:
        df = df.rename(columns={df.columns[0]: "Close"})
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    return df.sort_index()

@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _fetch_fred_macro_cached(name: str, start_date: str):
    """FRED 시리즈(FinanceDataReader 경유) 전용 6시간 캐시.

    FRED 금리·스프레드·WTI 현물가는 하루 한 번 갱신되는 일별 시리즈라
    30분 캐시로 데일리 브리핑(1시간 캐시)이 만료될 때마다 다시 받을
    이유가 없다. 가격 조회 구간의 느린 꼬리 중 하나였다. 원/달러
    (USD/KRW)는 장중 변동이 있어 이 경로를 타지 않고 30분 캐시를 유지한다.
    기준일은 화면 캡션의 asof로 표시된다."""
    if fdr is None:
        return None
    try:
        return _normalize_ohlcv(
            fdr.DataReader(MACRO_DICT[name]["ticker"], start_date))
    except Exception:
        return None

@st.cache_data(ttl=1800, show_spinner=False)
def _fetch_data_cached(name_or_ticker: str, start_date: str):
    """종목명 / 티커 / 매크로 이름 -> OHLCV DataFrame (실패 시 None).

    매크로 지표를 먼저 본다. 한글 이름("금 선물 (Gold)", "WTI 원유 현물" 등)은
    한국 종목 분기로 빠지면 get_yf_ticker가 공백 포함 문자열을 그대로
    야후에 넘기고, yfinance는 티커를 공백으로 쪼개 다운로드한다.
    그래서 "WTI 원유 현물"이 W&T Offshore(NYSE:WTI, 약 $2.94) 주가로
    조회되는 등 잘못된 시리즈가 들어왔고, 나머지 한글 매크로는 전부
    빈 결과였다. MACRO_DICT 키는 종목명이 아니므로 먼저 처리한다.
    티커에 공백이 있으면 야후 다운로드를 아예 건너뛴다(공백 포함 티커는
    존재하지 않으며, 쪼개지면 엉뚱한 종목을 가져올 수 있다)."""
    # FRED 일별 시리즈는 6시간 캐시 경로로 보낸다 (위 함수 주석 참고).
    if name_or_ticker in MACRO_DICT:
        _info = MACRO_DICT[name_or_ticker]
        if _info["source"] == "fdr" \
                and str(_info["ticker"]).startswith("FRED:"):
            return _fetch_fred_macro_cached(name_or_ticker, start_date)
    try:
        df = None
        if name_or_ticker in MACRO_DICT:
            info = MACRO_DICT[name_or_ticker]
            if info["source"] == "fdr":
                if fdr is None:
                    return None
                df = fdr.DataReader(info["ticker"], start_date)
            else:
                if yf is None:
                    return None
                df = yf.download(info["ticker"], start=start_date, progress=False, auto_adjust=False)
        else:
            krx_symbol = None
            if needs_krx_lookup(name_or_ticker):
                krx_df = _get_krx_df()
                if not krx_df.empty and name_or_ticker in krx_df["Name"].values:
                    krx_symbol = krx_df[krx_df["Name"] == name_or_ticker]["Code"].values[0]
            if krx_symbol is not None or needs_krx_lookup(name_or_ticker):
                # 한국 종목은 야후(.KS/.KQ)를 먼저 시도한다. 예전에는 KRX 종목을
                # FDR DataReader로만 받아 Streamlit Cloud 해외 IP에서 막히면
                # 데일리 한국 종목 12개가 전원 조회 실패했다. 야후가 비면 FDR로 폴백.
                try:
                    if yf is not None:
                        tk = get_yf_ticker(name_or_ticker)
                        if " " not in tk:
                            df = yf.download(tk, start=start_date,
                                             progress=False, auto_adjust=False)
                except Exception:
                    df = None
                if (df is None or df.empty) and krx_symbol is not None and fdr is not None:
                    try:
                        df = fdr.DataReader(krx_symbol, start_date)
                    except Exception:
                        df = None
            else:
                if yf is None:
                    return None
                tk = str(name_or_ticker).upper()
                if " " in tk:
                    return None
                df = yf.download(tk, start=start_date, progress=False, auto_adjust=False)
        return _normalize_ohlcv(df)
    except Exception:
        return None

def fetch_multi(names, start_date):
    """여러 자산을 종가 DataFrame 하나로 합치기.

    예전에는 자산을 하나씩 순차 조회해 자산 수만큼 시간이 걸렸다(6개면 6배).
    이제 8워커 병렬로 받아 가장 느린 자산 한 번만큼만 걸린다.
    입력 순서를 유지해 결과가 매번 같은 열 순서로 나온다."""
    names = list(dict.fromkeys(names))
    if not names:
        return pd.DataFrame()
    fetched = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_data, a, start_date): a for a in names}
        for fut in as_completed(futs):
            try:
                d = fut.result()
            except Exception:
                d = None
            if d is not None and not d.empty and "Close" in d.columns:
                fetched[futs[fut]] = d["Close"]
    out = pd.DataFrame()
    for a in names:
        if a in fetched:
            s = fetched[a].rename(a)
            out = s.to_frame() if out.empty else out.join(s, how="outer")
    return out.ffill().dropna(how="all") if not out.empty else out

def yahoo_ticker_for_name(name_or_ticker: str):
    """이름 -> 야후 티커. FDR(FRED 등) 매크로나 티커로 못 바꾸는
    한글명은 None을 돌려줘 개별 fetch_data 경로로 보낸다."""
    if name_or_ticker in MACRO_DICT:
        info = MACRO_DICT[name_or_ticker]
        return info["ticker"] if info["source"] == "yf" else None
    tk = get_yf_ticker(name_or_ticker)
    if " " in tk or needs_krx_lookup(tk):
        return None
    return tk

def split_bulk_yahoo_frame(df, tickers):
    """yf.download 다중 티커 결과 -> {티커: OHLCV}.

    group_by="ticker"면 열이 (티커, 항목), 기본값이면 (항목, 티커)
    순서라 양쪽을 모두 받아들인다. 일괄 프레임은 거래일 달력이 다른
    시장을 한 인덱스에 합치므로, 종목마다 종가가 없는 행(타 시장
    거래일·휴장일)을 버려야 개별 조회와 같은 시리즈가 된다."""
    out = {}
    if df is None or (hasattr(df, "empty") and df.empty):
        return out
    for tk in tickers:
        sub = None
        if isinstance(df.columns, pd.MultiIndex):
            if tk in df.columns.get_level_values(0):
                sub = df[tk]
            elif tk in df.columns.get_level_values(1):
                sub = df.xs(tk, axis=1, level=1)
        elif len(tickers) == 1:
            sub = df
        if sub is None or sub.empty:
            continue
        sub = sub.loc[:, ~sub.columns.duplicated()]
        if "Close" not in sub.columns:
            continue
        sub = sub.dropna(subset=["Close"])
        if sub.empty:
            continue
        if getattr(sub.index, "tz", None) is not None:
            sub.index = sub.index.tz_localize(None)
        out[tk] = sub.sort_index()
    return out

# 야후 일괄 조회 동시성 제한 (2026-12-17 v12 실험).
# v11에서 백테스트를 프리페치와 겹치자 총 콜드 시간은 52초로 같았고
# 가격 구간만 7초->33초로 느려졌다 — 동시 요청 포화가 확인됐다.
# 청크를 25->50으로 키우고, fetch_many가 몇 개 겹쳐 돌든 야후 일괄
# 다운로드 자체는 전역 세마포어로 최대 3개까지만 동시에 실행한다.
# 산식·값은 그대로고 조회 순서·동시성만 바뀐다.
YAHOO_BULK_CHUNK_SIZE = 50
YAHOO_BULK_MAX_CONCURRENT = 3
_YAHOO_BULK_SEMAPHORE = threading.BoundedSemaphore(YAHOO_BULK_MAX_CONCURRENT)

def fetch_many(names, start_date):
    """같은 시작일의 여러 이름을 한 번에 조회 -> {이름: OHLCV}.

    야후 티커는 yf.download 다중 티커 일괄 조회(50개씩, 전역 동시
    최대 3개)로 받는다. 종목마다 따로 받으면 요청마다 인증·연결
    비용이 붙고, 반대로 동시 일괄 호출이 너무 많으면 야후 응답이
    포화돼 가격 구간이 7초에서 33초로 느려진 사례가 있었다(v11).
    FDR 매크로와 일괄 조회에서 빠진 종목은 기존 fetch_data 개별
    경로로 폴백해 한국 종목 FDR 폴백 등 기존 동작을 유지한다."""
    names = list(dict.fromkeys(names))
    if not names:
        return {}
    start = normalize_start_date(start_date)
    ticker_by_name = {n: yahoo_ticker_for_name(n) for n in names}
    bulk_tickers = list(dict.fromkeys(
        t for t in ticker_by_name.values() if t))
    fetched = {}

    def _bulk(chunk):
        if yf is None:
            return {}
        try:
            with _YAHOO_BULK_SEMAPHORE:
                df = yf.download(chunk, start=start, progress=False,
                                 auto_adjust=False, group_by="ticker",
                                 threads=True)
        except Exception:
            return {}
        return split_bulk_yahoo_frame(df, chunk)

    chunks = [bulk_tickers[i:i + YAHOO_BULK_CHUNK_SIZE]
              for i in range(0, len(bulk_tickers), YAHOO_BULK_CHUNK_SIZE)]
    individual = [n for n in names if not ticker_by_name[n]]
    with ThreadPoolExecutor(max_workers=4) as ex:
        chunk_futs = [ex.submit(_bulk, c) for c in chunks]
        ind_futs = {ex.submit(fetch_data, n, start): n for n in individual}
        by_ticker = {}
        for fut in chunk_futs:
            try:
                by_ticker.update(fut.result() or {})
            except Exception:
                pass
        for fut in as_completed(ind_futs):
            try:
                res = fut.result()
            except Exception:
                res = None
            if res is not None and not res.empty and "Close" in res.columns:
                fetched[ind_futs[fut]] = res
    for n in names:
        tk = ticker_by_name[n]
        if tk and tk in by_ticker:
            fetched[n] = by_ticker[tk]
    # 일괄 조회에서 빠진 야후 종목만 개별 경로로 한 번 더 시도한다.
    missing = [n for n in names
               if n not in fetched and ticker_by_name[n]]
    if missing:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {ex.submit(fetch_data, n, start): n for n in missing}
            for fut in as_completed(futs):
                try:
                    res = fut.result()
                except Exception:
                    res = None
                if res is not None and not res.empty \
                        and "Close" in res.columns:
                    fetched[futs[fut]] = res
    return fetched

def resample_ohlcv(df: pd.DataFrame, freq: str) -> pd.DataFrame:
    if freq == "D" or df is None or df.empty:
        return df
    if "Open" in df.columns:
        agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
        if "Volume" in df.columns:
            agg["Volume"] = "sum"
        return df.resample(freq).agg({k: v for k, v in agg.items() if k in df.columns}).dropna()
    return df.resample(freq).last().dropna()

def perf_stats(prices: pd.Series, periods_per_year: int = 252) -> dict:
    """가격 시리즈 -> 핵심 성과 지표."""
    s = prices.dropna()
    if len(s) < 3:
        return {}
    rets = s.pct_change().dropna()
    total = s.iloc[-1] / s.iloc[0] - 1
    years = max(len(s) / periods_per_year, 1 / periods_per_year)
    cagr = (1 + total) ** (1 / years) - 1
    vol = rets.std() * np.sqrt(periods_per_year)
    sharpe = (rets.mean() * periods_per_year) / vol if vol and vol > 0 else np.nan
    dd = s / s.cummax() - 1
    return {
        "total_return": total, "cagr": cagr, "vol": vol, "sharpe": sharpe,
        "mdd": dd.min(), "last": s.iloc[-1],
        "high_52w_proxy": s.tail(periods_per_year).max(),
        "low_52w_proxy": s.tail(periods_per_year).min(),
    }

def _long_only_weights(w: np.ndarray) -> np.ndarray:
    """가중치를 롱온리(음수→0)로 만들고 합 1로 정규화. 전부 0이면 동일 비중."""
    w = np.clip(np.asarray(w, dtype=float), 0, None)
    w = np.where(np.isfinite(w), w, 0.0)
    s = float(w.sum())
    if s <= 0:
        return np.full(len(w), 1.0 / len(w)) if len(w) else w
    return w / s

def _clean_returns(returns: pd.DataFrame) -> pd.DataFrame:
    r = pd.DataFrame(returns).dropna(how="any")
    return r

def min_variance_weights(returns: pd.DataFrame) -> np.ndarray | None:
    """글로벌 최소분산 비중 (롱온리). 공분산 역행렬 닫힌 해 + 릿지 정규화.

    자산 2개 미만·관측 30일 미만이면 None. 특이 공분산(동일 자산 등)은
    pinv로 폴백한다. 클리핑 후 재정규화하므로 순수 최소분산보다
    변동성이 아주 조금 클 수 있다."""
    r = _clean_returns(returns)
    if r.shape[1] < 2 or len(r) < 30:
        return None
    cov = np.cov(r.values, rowvar=False)
    cov = np.atleast_2d(cov)
    ridge = 1e-8 * max(float(np.trace(cov)) / cov.shape[0], 1e-12)
    cov = cov + np.eye(cov.shape[0]) * ridge
    ones = np.ones(cov.shape[0])
    try:
        inv_ones = np.linalg.solve(cov, ones)
    except np.linalg.LinAlgError:
        inv_ones = np.linalg.pinv(cov) @ ones
    return _long_only_weights(inv_ones)

def max_sharpe_weights(returns: pd.DataFrame, rf_annual: float = 0.0) -> np.ndarray | None:
    """최대 샤프(접선) 비중 (롱온리). w ∝ Σ⁻¹(μ − rf).

    초과수익이 전부 0 이하이면 최소분산 비중으로 폴백한다."""
    r = _clean_returns(returns)
    if r.shape[1] < 2 or len(r) < 30:
        return None
    mu = r.values.mean(axis=0) - rf_annual / 252.0
    if np.all(mu <= 0):
        return min_variance_weights(r)
    cov = np.cov(r.values, rowvar=False)
    cov = np.atleast_2d(cov)
    ridge = 1e-8 * max(float(np.trace(cov)) / cov.shape[0], 1e-12)
    cov = cov + np.eye(cov.shape[0]) * ridge
    try:
        w = np.linalg.solve(cov, mu)
    except np.linalg.LinAlgError:
        w = np.linalg.pinv(cov) @ mu
    return _long_only_weights(w)

def portfolio_optimization(returns: pd.DataFrame, rf_annual: float = 0.0) -> dict:
    """동일비중·최소분산·최대샤프 3개 포트폴리오의 비중과 연환산 지표.

    반환: {"weights": DataFrame(자산 × 전략, %), "stats": DataFrame(전략 ×
    연 기대수익률/연 변동성/샤프), "cloud": DataFrame(무작위 포트폴리오
    500개의 연 변동성·연 기대수익률·샤프)}.
    연 기대수익률·변동성은 과거 일별 수익률의 단순 연환산(×252, ×√252)이며
    비용·세금 미반영, 미래 수익을 보장하지 않는다. 데이터가 부족하면 {}."""
    r = _clean_returns(returns)
    if r.shape[1] < 2 or len(r) < 30:
        return {}
    n = r.shape[1]
    mu = r.values.mean(axis=0) * 252
    cov = np.cov(r.values, rowvar=False) * 252
    w_eq = np.full(n, 1.0 / n)
    w_mv = min_variance_weights(r)
    w_ms = max_sharpe_weights(r, rf_annual)
    strategies = {"동일비중": w_eq, "최소분산": w_mv, "최대샤프": w_ms}
    w_rows, s_rows = [], []
    for name, w in strategies.items():
        if w is None:
            continue
        ret = float(mu @ w)
        vol = float(np.sqrt(max(w @ cov @ w, 0.0)))
        sharpe = (ret - rf_annual) / vol if vol > 0 else np.nan
        w_rows.append(pd.Series(w * 100, index=r.columns, name=name))
        s_rows.append({"전략": name, "연 기대수익률(%)": round(ret * 100, 2),
                       "연 변동성(%)": round(vol * 100, 2),
                       "샤프": round(sharpe, 2) if not np.isnan(sharpe) else np.nan})
    rng = np.random.default_rng(7)
    cloud_w = rng.dirichlet(np.ones(n), size=500)
    cloud_ret = cloud_w @ mu * 100
    cloud_vol = np.sqrt(np.einsum("ij,jk,ik->i", cloud_w, cov, cloud_w)) * 100
    cloud = pd.DataFrame({"연 변동성(%)": cloud_vol, "연 기대수익률(%)": cloud_ret})
    cloud["샤프"] = (cloud["연 기대수익률(%)"] - rf_annual * 100) / cloud["연 변동성(%)"]
    return {"weights": pd.DataFrame(w_rows).T.round(2),
            "stats": pd.DataFrame(s_rows).set_index("전략"),
            "cloud": cloud}

def style_fig(fig, height=560, title=None):
    """모든 차트 공통 스타일. 범례는 차트 아래, 제목은 왼쪽 위로 분리해 겹침 방지."""
    fig.update_layout(
        template="pb", height=height, hovermode="x unified",
        legend=dict(orientation="h", y=-0.16, x=0, font=dict(size=11), tracegroupgap=6),
        margin=dict(l=54, r=18, t=56, b=78),
    )
    fig.update_xaxes(automargin=True, tickfont=dict(size=11))
    fig.update_yaxes(automargin=True, tickfont=dict(size=11))
    if title:
        fig.update_layout(title=dict(text=title, x=0, xanchor="left", y=0.98,
                                     font=dict(size=15, color=NAVY)))
    return fig

def metric_row(items, per_row=3):
    """지표 카드를 한 줄에 per_row개씩 나눠 모바일에서도 글자가 겹치지 않게 표시.
    items: [(label, value), ...] 또는 [(label, value, delta), ...]"""
    for i in range(0, len(items), per_row):
        chunk = items[i:i + per_row]
        cols = st.columns(len(chunk))
        for col, item in zip(cols, chunk):
            if len(item) == 3:
                col.metric(item[0], item[1], delta=item[2])
            else:
                col.metric(item[0], item[1])

def download_csv(df: pd.DataFrame, label: str, filename: str):
    st.download_button(label, df.to_csv().encode("utf-8-sig"),
                       file_name=filename, mime="text/csv")

def _card_value_text(row) -> str:
    """카드 값 표시 문자열. 형식별 단위(금리 %·달러·원)를 붙인다."""
    v, fmt = row.get("값"), row.get("형식")
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "조회 실패"
    if np.isnan(v):
        return "조회 실패"
    if fmt == "rate":
        return f"{v:.2f}%"
    if fmt == "usd":
        return f"${v:,.2f}" if v < 1000 else f"${v:,.1f}"
    if fmt == "krw":
        return f"{v:,.1f}원"
    return f"{v:,.2f}"

def _card_change_text(row) -> str:
    """카드 전일 대비 문자열. 금리는 bp, 나머지는 절대값+%. """
    chg, diff, fmt = (row.get("전일대비(%)"), row.get("전일대비(절대)"),
                      row.get("형식"))
    try:
        chg, diff = float(chg), float(diff)
    except (TypeError, ValueError):
        return "데이터 없음"
    if np.isnan(chg) or np.isnan(diff):
        return "데이터 없음"
    if fmt == "rate":
        return f"{diff * 100:+.0f}bp ({chg:+.2f}%)"
    return f"{diff:+,.2f} ({chg:+.2f}%)"

def render_market_cards(rows, primary=False):
    """글로벌 마감 카드 그리드. 주요 지수는 상승 빨강/하락 파랑 채움,
    보조 지표는 흰 카드에 등락 글자색만 입힌다. 실패는 실패 카드."""
    if not rows:
        st.warning("카드 데이터를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
        return
    grid = "mkt-grid-primary" if primary else "mkt-grid-sub"
    cards = []
    for r in rows:
        direction = card_direction(r.get("전일대비(%)"))
        cls = direction if primary else "light"
        if r.get("실패"):
            cls = "failed"
        asof = (f"{asof_short(r['기준일'])} 종가 기준" if r.get("기준일")
                else "기준일 미상")
        if r.get("형식") == "rate" and r.get("기준일"):
            asof = f"{asof_short(r['기준일'])} 결정값 기준"
        cards.append(
            f'<div class="mkt-card {cls}">'
            f'<div class="lab">{_html.escape(str(r["라벨"]))}</div>'
            f'<div class="val">{_html.escape(_card_value_text(r))}</div>'
            f'<div class="chg {direction}">'
            f'{_html.escape(_card_change_text(r))}</div>'
            f'<div class="asof">{_html.escape(asof)}</div></div>')
    st.markdown(f'<div class="mkt-grid {grid}">{"".join(cards)}</div>',
                unsafe_allow_html=True)

def render_mcap_cards(rows, market):
    """시가총액 상위 카드 그리드 (이름·시총·등락률·가격 기준일)."""
    if not rows:
        st.info("시가총액 카드를 불러오지 못했습니다.")
        return
    cards = []
    for r in rows:
        direction = card_direction(r.get("전일대비(%)"))
        name = r["종목"]
        sub = US_COMPANY_NAME.get(name, "") if market == "미국" else ""
        try:
            chg_txt = f"{float(r['전일대비(%)']):+.2f}%"
        except (TypeError, ValueError):
            chg_txt = "등락률 없음"
        if isinstance(r.get("전일대비(%)"), float) \
                and np.isnan(r["전일대비(%)"]):
            chg_txt = "등락률 없음"
        asof = (f"가격 {asof_short(r['기준일'])} 종가" if r.get("기준일")
                else "가격 기준일 미상")
        cards.append(
            f'<div class="mkt-card light mcap-card">'
            f'<div class="lab">{_html.escape(str(name))}</div>'
            + (f'<div class="sub">{_html.escape(sub)}</div>' if sub else "")
            + f'<div class="val">{_html.escape(r["시가총액표시"])}</div>'
            f'<div class="chg {direction}">{_html.escape(chg_txt)}</div>'
            f'<div class="asof">{_html.escape(asof)}</div></div>')
    st.markdown(f'<div class="mkt-grid mkt-grid-mcap">{"".join(cards)}</div>',
                unsafe_allow_html=True)

def render_featured_cards(rows, empty_text):
    """규칙형 특징주 카드 그리드 (종목·등락률·규칙 라벨·RVOL·기준일).

    뉴스 이유는 표시하지 않는다 — 라벨은 가격·거래량 규칙 분류일 뿐이다."""
    if not rows:
        st.info(empty_text)
        return
    cards = []
    for r in rows:
        direction = card_direction(r.get("전일대비(%)"))
        name = r["종목"]
        sub = US_COMPANY_NAME.get(name, "") if r.get("시장") == "미국" else ""
        market_txt = {"미국": "🇺🇸 미국", "한국": "🇰🇷 한국"}.get(
            r.get("시장"), "")
        rvol = r.get("RVOL")
        rvol_txt = (f"RVOL {rvol:.1f}배" if rvol is not None
                    else "RVOL 없음")
        if r.get("라벨") == "최근 120거래일 고점 근접" \
                and r.get("고점대비(%)") is not None:
            rvol_txt += f" · 고점 대비 {r['고점대비(%)']:+.1f}%"
        asof = (f"가격 {asof_short(r['기준일'])} 종가"
                if r.get("기준일") else "가격 기준일 미상")
        cards.append(
            f'<div class="mkt-card light mcap-card">'
            f'<div class="lab">{_html.escape(str(name))}</div>'
            + (f'<div class="sub">{_html.escape(sub)}</div>' if sub else "")
            + f'<div class="val">{float(r["전일대비(%)"]):+.2f}%</div>'
            f'<div class="chg {direction}">'
            f'{_html.escape(str(r["라벨"]))}</div>'
            f'<div class="asof">{_html.escape(market_txt)} · '
            f'{_html.escape(rvol_txt)} · {_html.escape(asof)}</div></div>')
    st.markdown(f'<div class="mkt-grid mkt-grid-mcap">{"".join(cards)}</div>',
                unsafe_allow_html=True)

def render_sector_etf_bars(rows):
    """美 섹터·테마 ETF 등락 바. 0 기준 양쪽으로 뻗는 바 + 수치 표기."""
    if not rows:
        st.info("섹터·테마 ETF 데이터를 불러오지 못했습니다.")
        return
    parts = []
    for r in rows:
        direction = card_direction(r.get("전일대비(%)"))
        if r.get("실패"):
            bar = ""
            pc = '<div class="pc failed">조회 실패</div>'
        else:
            width = max(2.0, float(r.get("바길이(%)") or 0) / 2)
            left = 50 if direction == "up" else 50 - width
            bar = (f'<div class="etf-fill {direction}" '
                   f'style="left:{left:.1f}%;width:{width:.1f}%"></div>')
            pc = (f'<div class="pc {direction}">'
                  f'{float(r["전일대비(%)"]):+.2f}%</div>')
        parts.append(
            f'<div class="etf-row"><div class="nm">'
            f'{_html.escape(str(r["이름"]))} '
            f'<span class="tk">{_html.escape(str(r["티커"]))}</span></div>'
            f'<div class="etf-track">{bar}</div>{pc}</div>')
    st.markdown(f'<div class="etf-bars">{"".join(parts)}</div>',
                unsafe_allow_html=True)

def pct(x, digits=2):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x*100:+.{digits}f}%"

# ============================================================
# 2-1. 매크로 레짐 / 민감도 / 수급 프록시 — 순수 계산 함수
# (Streamlit 없이 단위 테스트 가능하게 분리)
# ============================================================
def zscore_percentile(series: pd.Series, window: int = 252) -> dict:
    """최근 window 구간에서 마지막 값의 z-score와 백분위(0~100)."""
    s = pd.Series(series).dropna()
    if len(s) < 20:
        return {}
    tail = s.tail(window)
    last = float(tail.iloc[-1])
    mu, sd = float(tail.mean()), float(tail.std())
    z = (last - mu) / sd if sd > 0 else 0.0
    pctile = float((tail <= last).mean() * 100)
    return {"last": last, "z": float(z), "percentile": pctile, "n": len(tail),
            "asof": tail.index[-1]}

def compute_regime_score(factors: dict) -> tuple:
    """매크로 레짐 점수 0~100 (50=중립, 높을수록 Risk-On).

    factors: {라벨: (series, sign, weight)}
      sign=+1 이면 지표 상승이 Risk-On, -1 이면 지표 상승이 Risk-Off.
    각 팩터 기여도는 sign*z 를 [-2.5, 2.5]로 클리핑해 가중평균한다.
    반환: (score, detail DataFrame)
    """
    rows, weighted, wsum = [], 0.0, 0.0
    for label, (series, sign, weight) in factors.items():
        st_ = zscore_percentile(series)
        if not st_:
            continue
        contrib = float(np.clip(sign * st_["z"], -2.5, 2.5) / 2.5)  # -1..1
        weighted += contrib * weight
        wsum += weight
        rows.append({
            "지표": label, "현재값": round(st_["last"], 3),
            "기준일": asof_short(st_.get("asof")),
            "z-score": round(st_["z"], 2), "백분위(%)": round(st_["percentile"], 1),
            "방향": "상승=Risk-On" if sign > 0 else "상승=Risk-Off",
            "기여도": round(contrib, 3), "가중치": weight,
        })
    if wsum == 0:
        return None, pd.DataFrame(rows)
    score = 50 + 50 * (weighted / wsum)
    return float(score), pd.DataFrame(rows)

def regime_label(score) -> str:
    if score is None:
        return "판단 불가"
    if score >= 65:
        return "Risk-On (위험 선호)"
    if score >= 55:
        return "약한 Risk-On"
    if score > 45:
        return "중립"
    if score > 35:
        return "약한 Risk-Off"
    return "Risk-Off (위험 회피)"

def regime_band(score: float) -> str:
    """히스토리용 3단 국면: Risk-On(>=65) / 중립 / Risk-Off(<=35)."""
    if score >= 65:
        return "Risk-On"
    if score <= 35:
        return "Risk-Off"
    return "중립"

def regime_history_series(factors: dict, window: int = 252,
                          min_periods: int = 120) -> pd.Series:
    """팩터별 일별 z-score를 가중합산한 레짐 점수 시계열 (0~100).

    factors: compute_regime_score와 같은 입력 {라벨: (series, sign, weight)}.
    각 팩터는 자기 관측치만으로 최근 window일 구간의 평균·표준편차로 z를
    구한다(휴장일 등 결측일은 제외). 그날 관측치가 없는 팩터는 마지막
    관측치를 유지한다 — 게이지가 마지막 유효값을 쓰는 규칙과 같다.
    그래서 마지막 날짜의 값은 compute_regime_score 결과와 일치한다.
    아직 관측이 시작되지 않은 팩터는 그 날짜의 가중치에서 제외한다.
    """
    if not factors:
        return pd.Series(dtype=float)
    contribs, weights = {}, {}
    for label, (series, sign, weight) in factors.items():
        s = pd.Series(series).dropna()
        if len(s) < min_periods:
            continue
        mu = s.rolling(window, min_periods=min_periods).mean()
        sd = s.rolling(window, min_periods=min_periods).std()
        z = (s - mu) / sd
        # 표준편차가 0인 평탄 구간은 z=0 (zscore_percentile과 동일 규칙).
        # 창이 덜 찬 구간(sd NaN)은 NaN 그대로 두어 히스토리에서 제외한다.
        z = z.mask(sd == 0, 0.0)
        contribs[label] = (np.clip(sign * z, -2.5, 2.5) / 2.5) * weight
        weights[label] = weight
    if not contribs:
        return pd.Series(dtype=float)
    df = pd.DataFrame(contribs).sort_index().ffill()
    w = df.notna().mul(pd.Series(weights)).sum(axis=1)
    total = df.sum(axis=1, min_count=1)
    out = 50 + 50 * (total / w)
    return out.dropna().rename("레짐 점수")

def regime_transitions(scores: pd.Series) -> pd.DataFrame:
    """점수 시계열에서 국면 전환 구간 목록. 반환: 시작일/종료일/국면/지속일수."""
    s = pd.Series(scores).dropna()
    if s.empty:
        return pd.DataFrame(columns=["시작일", "종료일", "국면", "지속일수"])
    bands = s.map(regime_band)
    # 연속된 같은 국면을 하나의 구간으로 묶는다
    group = (bands != bands.shift()).cumsum()
    rows = []
    for _, seg in bands.groupby(group):
        rows.append({
            "시작일": seg.index[0].strftime("%Y-%m-%d"),
            "종료일": seg.index[-1].strftime("%Y-%m-%d"),
            "국면": seg.iloc[0],
            "지속일수": len(seg),
        })
    return pd.DataFrame(rows)

def macro_sensitivity(stock_prices: pd.Series, macro_series: dict,
                      transforms: dict = None) -> pd.DataFrame:
    """종목 일별 수익률을 각 매크로 변화에 단변량 회귀한 민감도 표.

    macro_series: {라벨: 가격/수준 시리즈}
    transforms:   {라벨: 'pct'|'diff'} — 금리·스프레드는 'diff'(변화폭),
                  가격형 지표는 'pct'(변화율)가 기본.
    베타 해석: 매크로가 1단위(pct면 1%, diff면 1%p) 움직일 때 종목 수익률(%p).
    """
    transforms = transforms or {}
    # 백테스트에서 월말×종목마다 수천 번 호출되는 함수라 pandas 연산
    # (pct_change·reindex·Series 생성)을 numpy로 바꿨다. 값은 기존과 같다:
    # 종목 수익률은 결측 구간을 직전 값으로 채운 pct_change(pad)와 같게,
    # 매크로는 결측을 제거한 뒤 변화량을 구해 종목 날짜에 맞춘다.
    if isinstance(stock_prices, pd.Series):
        stock_index = stock_prices.index
        raw = stock_prices.to_numpy(dtype=float)
    else:
        raw = np.asarray(stock_prices, dtype=float)
        stock_index = pd.RangeIndex(len(raw))
    filled = raw
    if np.isnan(raw).any():
        filled = raw.copy()
        last_valid = np.nan
        for i in range(len(filled)):
            if np.isnan(filled[i]):
                filled[i] = last_valid
            else:
                last_valid = filled[i]
    y_all = np.full(len(raw), np.nan)
    if len(raw) > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            y_all[1:] = filled[1:] / filled[:-1] - 1
    rows = []
    for label, series in macro_series.items():
        if isinstance(series, pd.Series):
            s_index = series.index
            s_vals = series.to_numpy(dtype=float)
        else:
            s_vals = np.asarray(series, dtype=float)
            s_index = pd.RangeIndex(len(s_vals))
        if np.isnan(s_vals).any():
            keep = ~np.isnan(s_vals)
            s_vals, s_index = s_vals[keep], s_index[keep]
        if len(s_vals) < 30:
            continue
        change = np.full(len(s_vals), np.nan)
        if transforms.get(label) == "diff":
            change[1:] = np.diff(s_vals)
        else:
            with np.errstate(invalid="ignore", divide="ignore"):
                change[1:] = s_vals[1:] / s_vals[:-1] - 1
        if s_index.equals(stock_index):
            x_all = change
        elif s_index.is_unique and stock_index.is_unique:
            pos = stock_index.get_indexer(s_index)
            x_all = np.full(len(raw), np.nan)
            hit = pos >= 0
            x_all[pos[hit]] = change[hit]
        else:
            # 중복 날짜는 기존 reindex 동작(오류 포함)을 그대로 따른다.
            x_all = pd.Series(change, index=s_index) \
                .reindex(stock_index).to_numpy(dtype=float)
        ok = ~(np.isnan(x_all) | np.isnan(y_all))
        x, y = x_all[ok], y_all[ok]
        if len(x) < 30:
            continue
        x_std = float(x.std(ddof=1))
        if x_std == 0:
            continue
        xc, yc = x - x.mean(), y - y.mean()
        sxy = float((xc * yc).sum())
        sxx = float((xc * xc).sum())
        syy = float((yc * yc).sum())
        beta = sxy / sxx
        corr = sxy / np.sqrt(sxx * syy) if syy > 0 else np.nan
        rows.append({
            "매크로": label,
            "베타": round(float(beta), 4),
            "상관계수": round(float(corr), 3),
            "R²": round(float(corr) ** 2, 3),
            "1σ 충격 시 예상수익률(%)": round(float(beta * x_std * 100), 2),
            "관측수": len(x),
        })
    if not rows:
        return pd.DataFrame()
    # R² 내림차순, 결측 R²는 뒤로 (기존 sort_values와 같은 순서 규칙)
    rows.sort(key=lambda r: (np.isnan(r["R²"]),
                             -r["R²"] if not np.isnan(r["R²"]) else 0.0))
    return pd.DataFrame(rows).reset_index(drop=True)

def lead_lag_correlation(stock_prices: pd.Series, macro_series: pd.Series,
                         transform: str = "pct", max_lag: int = 20) -> pd.DataFrame:
    """선행-후행 상관 곡선. lag>0 = 매크로가 lag일 먼저 움직인 경우의 상관."""
    stock_ret = pd.Series(stock_prices).pct_change()
    s = pd.Series(macro_series).dropna()
    change = s.diff() if transform == "diff" else s.pct_change()
    rows = []
    for lag in range(-max_lag, max_lag + 1):
        joined = pd.concat([stock_ret.rename("y"), change.shift(lag).rename("x")], axis=1).dropna()
        corr = float(joined["y"].corr(joined["x"])) if len(joined) >= 30 else np.nan
        rows.append({"lag(일)": lag, "상관계수": round(corr, 3) if not np.isnan(corr) else np.nan})
    return pd.DataFrame(rows)

def flow_indicators(df: pd.DataFrame) -> tuple:
    """수급 프록시 지표. 반환: (요약 dict, 지표 시계열 DataFrame).

    OBV(누적 거래량 방향), MFI14(거래량 가중 RSI), CMF20(Chaikin Money Flow),
    RVOL(거래량/20일 평균), 롤링 VWAP20 괴리율, A/D 라인.
    실제 투자자별 수급이 아니라 가격·거래량에서 추정한 프록시다.
    """
    if df is None or df.empty or "Close" not in df.columns or "Volume" not in df.columns:
        return {}, pd.DataFrame()
    d = df.copy()
    close, vol = d["Close"].astype(float), d["Volume"].astype(float).fillna(0)
    high = d["High"].astype(float) if "High" in d.columns else close
    low = d["Low"].astype(float) if "Low" in d.columns else close
    out = pd.DataFrame(index=d.index)
    out["OBV"] = (np.sign(close.diff()).fillna(0) * vol).cumsum()
    tp = (high + low + close) / 3.0
    raw_flow = tp * vol
    pos = raw_flow.where(tp.diff() > 0, 0.0).rolling(14).sum()
    neg = raw_flow.where(tp.diff() < 0, 0.0).rolling(14).sum()
    # 하락 자금흐름이 0인 구간(전부 상승일)은 MFI=100, 양쪽 다 0이면 중립 50
    # 전부 상승 구간이면 neg=0 -> MFI 100, 전부 하락이면 pos=0 -> MFI 0 (NaN 방지)
    mfi = 100 - 100 / (1 + pos / neg.replace(0, np.nan))
    mfi = mfi.where(~((neg == 0) & (pos > 0)), 100.0)
    mfi = mfi.where(~((pos == 0) & (neg > 0)), 0.0)
    out["MFI14"] = mfi
    out.loc[(neg == 0) & (pos > 0), "MFI14"] = 100.0
    out.loc[(neg == 0) & (pos == 0), "MFI14"] = 50.0
    rng = (high - low).replace(0, np.nan)
    mfv = ((close - low) - (high - close)) / rng * vol
    out["CMF20"] = mfv.rolling(20).sum() / vol.rolling(20).sum().replace(0, np.nan)
    out["AD"] = mfv.fillna(0).cumsum()
    out["RVOL"] = vol / vol.rolling(20).mean().replace(0, np.nan)
    out["VWAP20"] = (tp * vol).rolling(20).sum() / vol.rolling(20).sum().replace(0, np.nan)
    out["VWAP괴리(%)"] = (close / out["VWAP20"] - 1) * 100
    last = out.iloc[-1]
    obv_20 = out["OBV"].iloc[-1] - out["OBV"].iloc[-21] if len(out) > 21 else np.nan
    avg_vol = float(vol.tail(20).mean()) if len(vol) >= 1 else np.nan
    summary = {
        "OBV_20일변화(평균거래량배)": float(obv_20 / avg_vol) if avg_vol and not np.isnan(obv_20) else np.nan,
        "MFI14": float(last["MFI14"]) if not np.isnan(last["MFI14"]) else np.nan,
        "CMF20": float(last["CMF20"]) if not np.isnan(last["CMF20"]) else np.nan,
        "RVOL": float(last["RVOL"]) if not np.isnan(last["RVOL"]) else np.nan,
        "VWAP괴리(%)": float(last["VWAP괴리(%)"]) if not np.isnan(last["VWAP괴리(%)"]) else np.nan,
    }
    return summary, out

def flow_summary_fast(df: pd.DataFrame) -> dict:
    """flow_indicators의 요약 dict만 numpy로 계산한다(시계열 DataFrame 미생성).

    버킷 백테스트는 월말마다 종목 요약만 필요한데, 전체 지표
    시계열을 만들면 그게 데일리 조회 시간의 큰 몫이었다. 값은
    flow_indicators 요약과 같아야 한다(단위 테스트로 대조)."""
    if df is None or df.empty or "Close" not in df.columns or "Volume" not in df.columns:
        return {}
    close = df["Close"].to_numpy(dtype=float)
    vol = np.nan_to_num(df["Volume"].to_numpy(dtype=float), nan=0.0)
    high = df["High"].to_numpy(dtype=float) if "High" in df.columns else close
    low = df["Low"].to_numpy(dtype=float) if "Low" in df.columns else close
    n = len(close)
    # 요약 지표는 전부 최근 20일(OBV 변화는 그 직전 종가까지)만 쓴다.
    # 긴 윈도우(백테스트 252일)를 전부 계산하지 않게 마지막 22일만 남긴다.
    # 길이 판정(n)은 원래 길이를 그대로 써서 값이 달라지지 않는다.
    if n > 22:
        close, vol, high, low = close[-22:], vol[-22:], high[-22:], low[-22:]
    def _last_roll_sum(a, w):
        return float(a[-w:].sum()) if n >= w else np.nan
    # OBV 20일 변화: 최근 20일 sign(종가변화)*거래량 합과 같다
    dclose = np.diff(close, prepend=close[0])
    obv20 = float((np.sign(dclose) * vol)[-20:].sum()) if n > 21 else np.nan
    avg_vol = float(vol[-20:].mean()) if n >= 1 else np.nan
    tp = (high + low + close) / 3.0
    dtp = np.diff(tp, prepend=np.nan)
    raw = tp * vol
    pos = _last_roll_sum(np.where(dtp > 0, raw, 0.0), 14)
    neg = _last_roll_sum(np.where(dtp < 0, raw, 0.0), 14)
    if np.isnan(pos) or np.isnan(neg):
        mfi = np.nan
    elif neg == 0 and pos > 0:
        mfi = 100.0
    elif pos == 0 and neg > 0:
        mfi = 0.0
    elif neg == 0 and pos == 0:
        mfi = 50.0
    else:
        mfi = 100 - 100 / (1 + pos / neg)
    rng = high - low
    with np.errstate(invalid="ignore", divide="ignore"):
        mfv = np.where(rng != 0, ((close - low) - (high - close)) / np.where(rng == 0, 1, rng) * vol, np.nan)
    vol20 = _last_roll_sum(vol, 20)
    cmf = (_last_roll_sum(np.nan_to_num(mfv, nan=0.0), 20) / vol20
           if vol20 and not np.isnan(vol20) else np.nan)
    # mfv에 NaN이 섞인 구간은 원래 rolling sum도 NaN이다
    if n >= 20 and np.isnan(mfv[-20:]).any():
        cmf = np.nan
    rvol = float(vol[-1] / (vol20 / 20)) if vol20 and not np.isnan(vol20) else np.nan
    vwap = _last_roll_sum(raw, 20) / vol20 if vol20 and not np.isnan(vol20) else np.nan
    return {
        "OBV_20일변화(평균거래량배)": float(obv20 / avg_vol) if avg_vol and not np.isnan(obv20) else np.nan,
        "MFI14": float(mfi) if not np.isnan(mfi) else np.nan,
        "CMF20": float(cmf) if not np.isnan(cmf) else np.nan,
        "RVOL": float(rvol) if not np.isnan(rvol) else np.nan,
        "VWAP괴리(%)": float((close[-1] / vwap - 1) * 100) if vwap and not np.isnan(vwap) else np.nan,
    }

def flow_proxy_score(summary: dict) -> tuple:
    """수급 프록시 요약 -> (-5~+5 점수, 판정, 근거 문장).

    CMF(±2)·OBV 20일 변화(±2)·MFI 구간(±1)을 합친 규칙 점수다.
    실제 투자자별 매매가 아니라 가격·거래량 프록시의 방향 요약이며,
    MFI 80 이상은 유입이 강해도 과열로 따로 표시한다."""
    s = summary or {}
    def _v(key):
        v = s.get(key)
        return float(v) if v is not None and not pd.isna(v) else np.nan
    cmf, obv, mfi = _v("CMF20"), _v("OBV_20일변화(평균거래량배)"), _v("MFI14")
    score, notes = 0, []
    if not np.isnan(cmf):
        score += 2 if cmf > 0.05 else 1 if cmf > 0 else -2 if cmf < -0.05 else -1 if cmf < 0 else 0
        notes.append(f"CMF {cmf:+.3f}({'자금 유입 쪽' if cmf > 0 else '자금 유출 쪽' if cmf < 0 else '중립'})")
    if not np.isnan(obv):
        score += 2 if obv > 5 else 1 if obv > 0 else -2 if obv < -5 else -1 if obv < 0 else 0
        notes.append(f"OBV 20일 {obv:+.1f}배")
    if not np.isnan(mfi):
        if mfi >= 80:
            notes.append(f"MFI {mfi:.0f} 과열 구간")
        elif mfi >= 55:
            score += 1; notes.append(f"MFI {mfi:.0f} 매수 우위")
        elif mfi <= 20:
            notes.append(f"MFI {mfi:.0f} 과매도 구간")
        elif mfi <= 45:
            score -= 1; notes.append(f"MFI {mfi:.0f} 매도 우위")
        else:
            notes.append(f"MFI {mfi:.0f} 중립")
    if np.isnan(cmf) and np.isnan(obv) and np.isnan(mfi):
        return np.nan, "계산 불가", "거래량 데이터 부족"
    verdict = ("유입 우세" if score >= 3 else "유입 쪽" if score >= 1 else
               "유출 우세" if score <= -3 else "유출 쪽" if score <= -1 else "중립")
    if not np.isnan(mfi) and mfi >= 80 and score > 0:
        verdict += " · 과열 주의"
    return score, verdict, " · ".join(notes)

def flow_proxy_row(name: str, df: pd.DataFrame):
    """종목 OHLCV -> 수급 프록시 비교 표 한 행 (계산 불가면 None)."""
    summary, _ = flow_indicators(df)
    if not summary:
        return None
    score, verdict, note = flow_proxy_score(summary)
    if pd.isna(score):
        return None
    close = df["Close"].astype(float).dropna()
    ret20 = (close.iloc[-1] / close.iloc[-21] - 1) * 100 if len(close) > 20 else np.nan
    return {"종목": name, "기준일": asof_short(close.index[-1]),
            "수급점수(-5~+5)": score, "판정": verdict,
            "최근20일수익률(%)": ret20, "CMF20": summary.get("CMF20", np.nan),
            "MFI14": summary.get("MFI14", np.nan),
            "OBV20일변화(평균거래량배)": summary.get("OBV_20일변화(평균거래량배)", np.nan),
            "RVOL": summary.get("RVOL", np.nan),
            "VWAP괴리(%)": summary.get("VWAP괴리(%)", np.nan), "근거": note}

def flow_proxy_table(dfs: dict) -> pd.DataFrame:
    """{종목: OHLCV} -> 수급점수 내림차순 비교 표. 실패 종목은 제외."""
    rows = [r for name, df in (dfs or {}).items()
            if (r := flow_proxy_row(name, df)) is not None]
    if not rows:
        return pd.DataFrame()
    return (pd.DataFrame(rows)
            .sort_values("수급점수(-5~+5)", ascending=False)
            .reset_index(drop=True))

def etf_proxy_table(data: dict, benchmark_name: str = "KODEX 200") -> pd.DataFrame:
    """{(티커, ETF명): OHLCV} -> ETF 수급 프록시 비교 표.

    KRX 구성내역(PDF)을 못 가져올 때의 폴백 전용이다. 실제 패시브
    편입·자금 유입액이 아니라 가격·거래량 프록시(수급점수 -5~+5,
    벤치마크 대비 상대수익)로만 순위를 매긴다. 수급점수 내림차순,
    동점이면 1개월 상대수익 내림차순. 계산 불가 ETF는 제외한다."""
    bench = None
    for (_tk, nm), df in (data or {}).items():
        if nm == benchmark_name and df is not None and not df.empty:
            bench = df["Close"]
            break
    rows = []
    for (ticker, name), df in (data or {}).items():
        if df is None or df.empty or "Close" not in df.columns:
            continue
        close = df["Close"].astype(float).dropna()
        if len(close) < 22:
            continue
        summary, _ = flow_indicators(df)
        score, verdict, note = flow_proxy_score(summary)
        if pd.isna(score):
            continue
        def _ret(days):
            return (float(close.iloc[-1] / close.iloc[-1 - days] - 1) * 100
                    if len(close) > days else np.nan)
        rows.append({
            "ETF": name, "티커": ticker, "기준일": asof_short(close.index[-1]),
            "수급점수(-5~+5)": score, "판정": verdict,
            "최근가": round(float(close.iloc[-1]), 0),
            "1개월 수익률(%)": round(_ret(21), 2),
            "3개월 수익률(%)": round(_ret(63), 2) if len(close) > 63 else np.nan,
            "KODEX200 대비 상대수익 1개월(%)": round(
                relative_strength_pct(close, bench, 21), 2) if bench is not None else np.nan,
            "KODEX200 대비 상대수익 3개월(%)": round(
                relative_strength_pct(close, bench, 63), 2) if bench is not None else np.nan,
            "거래량 급증률(RVOL)": round(summary.get("RVOL", np.nan), 2),
            "MFI14": round(summary.get("MFI14", np.nan), 0),
            "CMF20": round(summary.get("CMF20", np.nan), 3),
            "VWAP 괴리(%)": round(summary.get("VWAP괴리(%)", np.nan), 2),
            "근거": note,
        })
    if not rows:
        return pd.DataFrame()
    return (pd.DataFrame(rows)
            .sort_values(["수급점수(-5~+5)", "KODEX200 대비 상대수익 1개월(%)"],
                         ascending=False)
            .reset_index(drop=True))

# ============================================================
# 2-2. 데일리 브리핑 — 순수 계산 함수 (Streamlit 없이 단위 테스트 가능)
# ============================================================
def daily_index_rows(prices: pd.DataFrame) -> pd.DataFrame:
    """지수/매크로 종가표 -> 마지막 가격, 전일 대비 변화율.
    FRED 금리처럼 수준(레벨) 자체가 의미 있는 시리즈도 같은 방식으로
    마지막 값과 전일 대비 변화(bp 단위는 호출 측에서 표시)를 낸다."""
    rows = []
    if prices is None or prices.empty:
        return pd.DataFrame(columns=["자산", "현재값", "전일 대비(%)"])
    for col in prices.columns:
        s = pd.Series(prices[col]).dropna()
        if len(s) < 2:
            continue
        last, prev = float(s.iloc[-1]), float(s.iloc[-2])
        rows.append({"자산": col, "현재값": last,
                     "전일 대비(%)": (last / prev - 1) * 100 if prev != 0 else np.nan,
                     "기준일": s.index[-1].strftime("%Y-%m-%d")})
    return pd.DataFrame(rows)

def daily_pick_metrics(close: pd.Series, flow_summary: dict,
                       info_row: dict | None = None) -> dict:
    """종목 종가 시리즈 + 수급 요약 + 스크리너 행 -> 추천 점수용 지표 dict.
    반환값이 부족하면(관측일 < 65일) None을 돌려 추천에서 제외한다."""
    if close is None:
        return None
    vals = (close.to_numpy(dtype=float) if isinstance(close, pd.Series)
            else np.asarray(close, dtype=float))
    vals = vals[~np.isnan(vals)]
    if len(vals) < 65:
        return None
    # 지표는 전부 최근 64일(3개월 수익률) 안에서 계산된다.
    vals = vals[-64:]
    flow = flow_summary or {}
    def _ret(days):
        if len(vals) <= days:
            return np.nan
        return float(vals[-1] / vals[-days - 1] - 1)
    ma20 = float(vals[-20:].mean()); ma60 = float(vals[-60:].mean())
    last = float(vals[-1])
    with np.errstate(invalid="ignore", divide="ignore"):
        rets60 = (vals[1:] / vals[:-1] - 1)[-60:]
    vol60 = float(np.nanstd(rets60, ddof=1) * np.sqrt(252)) \
        if len(vals) >= 61 else np.nan
    info_row = info_row or {}
    return {
        "1개월 수익률(%)": _ret(21) * 100,
        "3개월 수익률(%)": _ret(63) * 100,
        "MA20 위": bool(last > ma20),
        "MA60 위": bool(last > ma60),
        "60일 변동성(%)": vol60 * 100 if not np.isnan(vol60) else np.nan,
        "CMF20": float(flow.get("CMF20", np.nan)) if flow.get("CMF20") is not None else np.nan,
        "MFI14": float(flow.get("MFI14", np.nan)) if flow.get("MFI14") is not None else np.nan,
        "RVOL": float(flow.get("RVOL", np.nan)) if flow.get("RVOL") is not None else np.nan,
        "OBV 상승": bool(flow.get("OBV_20일변화(평균거래량배)", np.nan) not in (None, np.nan)
                        and flow.get("OBV_20일변화(평균거래량배)") > 0),
        "Fwd PER": float(info_row.get("forwardPE", np.nan)) if info_row.get("forwardPE") is not None else np.nan,
        "ROE(%)": float(info_row.get("returnOnEquity", np.nan)) if info_row.get("returnOnEquity") is not None else np.nan,
        "배당수익률(%)": float(info_row.get("dividendYield", np.nan)) if info_row.get("dividendYield") is not None else np.nan,
    }

def daily_pick_score(m: dict, regime_score) -> tuple:
    """데일리 추천 점수 0~100 + 근거/주의 문장. 규칙 기반, 임의 선정 없음.

    - 모멘텀 30점: 1개월 수익률(15) + 3개월 수익률(10) + 이평 위(5)
    - 수급 30점: CMF 양수(15) + MFI 적정 구간(10) + 거래량 급증·OBV(5)
    - 밸류에이션 20점: Fwd PER 적정(10) + ROE(10)
    - 레짐 적합 20점: Risk-Off(<45)면 저변동성·배당 우대, Risk-On(>=55)면
      모멘텀 우대, 중립이면 절반. 레짐이 없으면 중립 10점.
    근거·주의 문장은 점수에 실제로 기여한 항목에서만 만든다.
    """
    if not m:
        return 0.0, [], ["데이터 부족"]
    reasons, cautions = [], []
    score = 0.0
    r1 = m.get("1개월 수익률(%)", np.nan)
    if not np.isnan(r1):
        score += float(np.clip((r1 + 10) / 25, 0, 1)) * 15
        if r1 >= 5:
            reasons.append(f"1개월 +{r1:.1f}% 상승 모멘텀")
        elif r1 <= -5:
            cautions.append(f"1개월 {r1:.1f}% 하락 중")
    r3 = m.get("3개월 수익률(%)", np.nan)
    if not np.isnan(r3):
        score += float(np.clip((r3 + 20) / 50, 0, 1)) * 10
        if r3 >= 10:
            reasons.append(f"3개월 +{r3:.1f}% 추세 유지")
    if m.get("MA20 위"):
        score += 3; reasons.append("20일 이평 위")
    if m.get("MA60 위"):
        score += 2; reasons.append("60일 이평 위")
    cmf = m.get("CMF20", np.nan)
    if not np.isnan(cmf):
        if cmf > 0.1:
            score += 15; reasons.append(f"자금 유입 우세(CMF +{cmf:.2f})")
        elif cmf > 0:
            score += 10; reasons.append("자금 소폭 유입(CMF 양수)")
        elif cmf < -0.1:
            cautions.append(f"자금 유출 우세(CMF {cmf:.2f})")
    mfi = m.get("MFI14", np.nan)
    if not np.isnan(mfi):
        if 40 <= mfi <= 70:
            score += 10; reasons.append(f"수급 과열 아님(MFI {mfi:.0f})")
        elif mfi > 80:
            cautions.append(f"단기 과열 주의(MFI {mfi:.0f})")
        elif mfi < 20:
            cautions.append(f"단기 과매도 구간(MFI {mfi:.0f})")
        else:
            score += 5
    rvol = m.get("RVOL", np.nan)
    if not np.isnan(rvol) and rvol > 1.5:
        score += 3; reasons.append(f"거래량 급증({rvol:.1f}배)")
    elif not np.isnan(rvol) and rvol > 1.0:
        score += 2
    if m.get("OBV 상승"):
        score += 2; reasons.append("OBV 상승(거래량 동반 매수)")
    pe = m.get("Fwd PER", np.nan)
    if not np.isnan(pe):
        if 5 <= pe <= 25:
            score += 10; reasons.append(f"밸류에이션 적정(Fwd PER {pe:.1f})")
        elif 25 < pe <= 40:
            score += 5
        elif pe > 60:
            cautions.append(f"고밸류에이션 주의(Fwd PER {pe:.1f})")
    roe = m.get("ROE(%)", np.nan)
    if not np.isnan(roe):
        if roe >= 15:
            score += 10; reasons.append(f"높은 자기자본이익률(ROE {roe:.0f}%)")
        elif roe >= 5:
            score += 5
        elif roe < 0:
            cautions.append("적자(ROE 음수)")
    vol = m.get("60일 변동성(%)", np.nan)
    if regime_score is None:
        score += 10
    elif regime_score < 45:  # Risk-Off: 저변동성·배당 우대
        if not np.isnan(vol) and vol < 30:
            score += 15; reasons.append(f"방어 국면에 맞는 낮은 변동성({vol:.0f}%)")
        elif not np.isnan(vol) and vol > 60:
            cautions.append(f"방어 국면인데 변동성 높음({vol:.0f}%)")
        else:
            score += 10
        div = m.get("배당수익률(%)", np.nan)
        if not np.isnan(div) and div >= 1.0:
            score += 5; reasons.append(f"배당 {div:.1f}%")
    elif regime_score >= 55:  # Risk-On: 모멘텀 우대
        if not np.isnan(r3) and r3 >= 10:
            score += 15
        elif not np.isnan(r3) and r3 >= 0:
            score += 10
        else:
            score += 5
        if not np.isnan(vol) and vol > 60:
            cautions.append(f"변동성 높음({vol:.0f}%) — Risk-On 국면에서도 급락 주의")
        else:
            score += 5
    else:
        score += 10
        if not np.isnan(vol) and vol < 30:
            score += 5
    return float(np.clip(score, 0, 100)), reasons, cautions

def daily_movers(chg: pd.DataFrame) -> tuple:
    """전일 대비 변화율 표(내림차순 정렬) -> (급등 Top 3, 급락 Top 3).
    급등은 양수인 종목만, 급락은 음수인 종목만 포함한다. 예전에는 정렬 상위 3개를
    그대로 '급등'으로 보여 마이너스 종목(META -0.28% 등)이 급등 목록에 들어갔다.
    해당 방향 종목이 없으면 빈 표를 돌려 화면에 '없음'으로 표시한다."""
    if chg is None or chg.empty or "전일 대비(%)" not in chg.columns:
        return pd.DataFrame(), pd.DataFrame()
    up = chg[chg["전일 대비(%)"] > 0].head(3).reset_index(drop=True)
    down = chg[chg["전일 대비(%)"] < 0].tail(3).iloc[::-1].reset_index(drop=True)
    return up, down

# 규칙형 특징주 카드 (2026-12-29 v23): 뉴스 이유·확정/기대/주의 라벨은
# 출처를 확인할 수 없어 만들지 않는다. 이미 받아 둔 등락률·RVOL·종가만으로
# 분류하므로 추가 조회가 없고, 이유는 확인되지 않았음을 화면에 명시한다.
FEATURED_REASON_NOTE = "이유는 확인되지 않음 — 가격·거래량 규칙 분류"
FEATURED_MOVE_FLOOR_PCT = 2.0  # 급등/급락 라벨 최소 절댓값 등락률(%)

def _featured_float(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(out) else out

def near_high_pct_from_closes(closes, window=120, min_days=65):
    """종가 목록에서 최근 window 거래일 고점 대비 거리(%).

    유효 종가가 min_days 미만이면 None(라벨 판정 제외). 고점과 같으면
    0.0, 아래면 음수. 프리페치한 200일치 종가에 적용한다."""
    vals = [v for v in (_featured_float(c) for c in (closes or []))
            if v is not None and v > 0]
    if len(vals) < min_days:
        return None
    recent = vals[-window:]
    peak = max(recent)
    if peak <= 0:
        return None
    return (recent[-1] / peak - 1.0) * 100.0

def _featured_label(chg_pct, rvol, near_high_pct):
    if chg_pct is None or chg_pct == 0.0:
        return None  # 방향 없음 — 급락으로 잘못 붙이지 않음
    up = chg_pct > 0
    if abs(chg_pct) >= FEATURED_MOVE_FLOOR_PCT:
        if rvol is not None and rvol >= 1.5:
            return "급등+거래량 동반" if up else "급락+거래량 동반"
        if rvol is not None and rvol < 1.0 and abs(chg_pct) >= 3.0:
            return "급등·거래량 없음" if up else "급락·거래량 없음"
    if up and near_high_pct is not None and near_high_pct >= -2.0:
        return "최근 120거래일 고점 근접"
    return None

def featured_card_rows(chg, flow_by, near_high=None, top_n=3,
                       market_by=None) -> dict:
    """규칙 라벨이 붙는 종목을 상승/하락 분리해 카드 행으로 반환.

    chg: {종목명: 등락률%} 또는 DataFrame(종목/전일 대비(%)/기준일).
    flow_by: {종목명: {"RVOL": float, ...}} (flow_summary_fast 키).
    near_high: {종목명: 고점 대비 거리%}. market_by: {종목명: 시장}.
    반환: {"up": [행...], "down": [행...]} 각 등락률 절댓값 내림차순."""
    items = []
    if chg is not None and hasattr(chg, "columns"):
        try:
            asofs = (chg["기준일"] if "기준일" in chg.columns
                     else [None] * len(chg))
            items = list(dict(zip(
                chg["종목"],
                zip(chg["전일 대비(%)"], asofs))).items())
            items = [(name, pct, asof) for name, (pct, asof) in items]
        except (KeyError, TypeError):
            items = []
    elif isinstance(chg, dict):
        items = [(name, pct, None) for name, pct in chg.items()]
    near_high = near_high or {}
    flow_by = flow_by or {}
    market_by = market_by or {}
    up_rows, down_rows = [], []
    for name, raw_pct, asof in items:
        pct = _featured_float(raw_pct)
        if pct is None:
            continue
        flow = flow_by.get(name) or {}
        rvol = _featured_float(flow.get("RVOL", flow.get("rvol")))
        nh = _featured_float(near_high.get(name))
        label = _featured_label(pct, rvol, nh)
        if label is None:
            continue
        row = {"종목": name, "시장": market_by.get(name),
               "전일대비(%)": pct, "RVOL": rvol,
               "고점대비(%)": nh, "라벨": label,
               "기준일": asof, "비고": FEATURED_REASON_NOTE}
        (up_rows if pct > 0 else down_rows).append(row)
    up_rows.sort(key=lambda r: abs(r["전일대비(%)"]), reverse=True)
    down_rows.sort(key=lambda r: abs(r["전일대비(%)"]), reverse=True)
    return {"up": up_rows[:top_n], "down": down_rows[:top_n]}

def daily_top_picks(picks_df: pd.DataFrame, market: str, n: int = 5) -> pd.DataFrame:
    """추천 표에서 한 시장의 상위 n개만 뽑는다 (점수 내림차순)."""
    if picks_df is None or picks_df.empty:
        return pd.DataFrame()
    out = picks_df[picks_df["시장"] == market].sort_values(
        "데일리 점수", ascending=False).head(n).reset_index(drop=True)
    return out

# ============================================================
# 2-3. 데일리 추천 버킷 + 백테스트 — 순수 계산 함수
# ============================================================
# 버킷 3개: 기술적 분석 / 시황 종합(레짐+수급) / 매크로·경제 시계열.
# 밸류·배당 버킷은 info(현재 Fwd PER/ROE)가 과거 시점 값이 없어 백테스트를
# 정직하게 만들 수 없어 제외했다. 종합 Top 10 표는 별도로 유지한다.

def rsi_value(close: pd.Series, period: int = 14) -> float:
    """Wilder RSI 마지막 값 (0~100). 데이터가 부족하면 NaN.

    pandas ewm(alpha=1/period, adjust=False)과 같은 재귀를 numpy 값으로
    직접 돌린다(백테스트에서 종목×월말마다 호출돼 pandas 연산이 병목이었다).
    첫 변화량이 지수평균의 시작값이 되는 규칙도 기존과 같다."""
    vals = (close.to_numpy(dtype=float) if isinstance(close, pd.Series)
            else np.asarray(close, dtype=float))
    vals = vals[~np.isnan(vals)]
    if len(vals) < period + 2:
        return np.nan
    alpha = 1.0 / period
    gain = loss = 0.0
    for i in range(1, len(vals)):
        delta = vals[i] - vals[i - 1]
        g = delta if delta > 0 else 0.0
        l = -delta if delta < 0 else 0.0
        if i == 1:
            gain, loss = g, l
        else:
            gain += alpha * (g - gain)
            loss += alpha * (l - loss)
    if loss == 0:
        return 100.0 if gain > 0 else np.nan
    rs = gain / loss
    return float(100 - 100 / (1 + rs))

def bucket_technical_score(close: pd.Series) -> tuple:
    """기술적 버킷 점수 0~100 + 근거/주의. 모멘텀·이평·RSI만 쓴다.
    - 1개월 수익률 40점, 3개월 수익률 25점, 이평 위 15점, RSI 적정 구간 20점.
    RSI 40~70이면 적정, 70 초과는 과열(감점·주의), 30 미만은 과매도(주의)."""
    if close is None:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    s = (close.to_numpy(dtype=float) if isinstance(close, pd.Series)
         else np.asarray(close, dtype=float))
    s = s[~np.isnan(s)]
    if len(s) < 65:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    reasons, cautions = [], []
    score = 0.0
    def _ret(days):
        return float(s[-1] / s[-days - 1] - 1) if len(s) > days else np.nan
    r1, r3 = _ret(21), _ret(63)
    if not np.isnan(r1):
        score += float(np.clip((r1 + 0.10) / 0.25, 0, 1)) * 40
        if r1 >= 0.05:
            reasons.append(f"1개월 +{r1*100:.1f}% 상승 모멘텀")
        elif r1 <= -0.05:
            cautions.append(f"1개월 {r1*100:.1f}% 하락 중")
    if not np.isnan(r3):
        score += float(np.clip((r3 + 0.20) / 0.50, 0, 1)) * 25
        if r3 >= 0.10:
            reasons.append(f"3개월 +{r3*100:.1f}% 추세 유지")
    last = float(s[-1])
    if last > float(s[-20:].mean()):
        score += 8; reasons.append("20일 이평 위")
    if last > float(s[-60:].mean()):
        score += 7; reasons.append("60일 이평 위")
    rsi = rsi_value(s)
    if not np.isnan(rsi):
        if 40 <= rsi <= 70:
            score += 20; reasons.append(f"RSI {rsi:.0f} 적정 구간")
        elif rsi > 70:
            score += 5; cautions.append(f"RSI {rsi:.0f} 과매수 구간")
        elif rsi < 30:
            score += 5; cautions.append(f"RSI {rsi:.0f} 과매도 구간")
        else:
            score += 12
    return float(np.clip(score, 0, 100)), reasons, cautions

def bucket_flow_score(metrics: dict, regime_score) -> tuple:
    """시황 종합 버킷 점수 0~100 + 근거/주의. 수급 70점 + 레짐 적합 30점.
    metrics는 daily_pick_metrics 결과 dict. 수급이 약하면 점수가 낮고,
    현재 레짐(Risk-On/Off)에 맞는 종목(방어 국면=저변동성·배당,
    공격 국면=모멘텀)에 가점을 준다."""
    if not metrics:
        return 0.0, [], ["데이터 부족"]
    reasons, cautions = [], []
    score = 0.0
    cmf = metrics.get("CMF20", np.nan)
    if not np.isnan(cmf):
        if cmf > 0.1:
            score += 25; reasons.append(f"자금 유입 우세(CMF +{cmf:.2f})")
        elif cmf > 0:
            score += 17; reasons.append("자금 소폭 유입(CMF 양수)")
        elif cmf < -0.1:
            cautions.append(f"자금 유출 우세(CMF {cmf:.2f})")
    mfi = metrics.get("MFI14", np.nan)
    if not np.isnan(mfi):
        if 40 <= mfi <= 70:
            score += 20; reasons.append(f"수급 과열 아님(MFI {mfi:.0f})")
        elif mfi > 80:
            cautions.append(f"단기 과열 주의(MFI {mfi:.0f})")
        elif mfi < 20:
            score += 8; cautions.append(f"단기 과매도 구간(MFI {mfi:.0f})")
        else:
            score += 12
    rvol = metrics.get("RVOL", np.nan)
    if not np.isnan(rvol) and rvol > 1.5:
        score += 15; reasons.append(f"거래량 급증({rvol:.1f}배)")
    elif not np.isnan(rvol) and rvol > 1.0:
        score += 10
    if metrics.get("OBV 상승"):
        score += 10; reasons.append("OBV 상승(거래량 동반 매수)")
    vol = metrics.get("60일 변동성(%)", np.nan)
    if regime_score is None:
        score += 15
    elif regime_score < 45:  # Risk-Off: 저변동성·배당 우대
        if not np.isnan(vol) and vol < 30:
            score += 22; reasons.append(f"방어 국면에 맞는 낮은 변동성({vol:.0f}%)")
        elif not np.isnan(vol) and vol > 60:
            cautions.append(f"방어 국면인데 변동성 높음({vol:.0f}%)")
        else:
            score += 15
        div = metrics.get("배당수익률(%)", np.nan)
        if not np.isnan(div) and div >= 1.0:
            score += 8; reasons.append(f"배당 {div:.1f}%")
    elif regime_score >= 55:  # Risk-On: 모멘텀 우대
        r3 = metrics.get("3개월 수익률(%)", np.nan)
        if not np.isnan(r3) and r3 >= 10:
            score += 25; reasons.append("공격 국면에 맞는 강한 모멘텀")
        elif not np.isnan(r3) and r3 >= 0:
            score += 18
        else:
            score += 8
        if not np.isnan(vol) and vol > 60:
            score += 5; cautions.append(f"변동성 높음({vol:.0f}%) — 급락 주의")
        else:
            score += 5
    else:
        score += 15
        if not np.isnan(vol) and vol < 30:
            score += 8
    return float(np.clip(score, 0, 100)), reasons, cautions

def bucket_macro_score(close: pd.Series, macro_series: dict,
                       transforms: dict = None) -> tuple:
    """매크로 버킷 점수 0~100 + 근거/주의 + 정렬된 매크로 기여 목록.
    macro_sensitivity로 종목의 매크로 베타를 구하고, 최근 20일 매크로
    방향과 베타 부호가 맞으면(기대 수익률 양수) 가점한다.
    기대 수익률 = Σ 베타 × 최근 20일 매크로 변화, 점수 = 50 + 5 × 기대(%p)로
    [-10%p, +10%p] 구간을 0~100점으로 바꾼다. R² < 0.05인 매크로는 제외한다."""
    if close is None:
        return 0.0, [], ["데이터 부족"], []
    # 종목 날짜 인덱스는 매크로 정렬에 필요해 시리즈로 유지한다(결측 제거).
    s = close.dropna() if isinstance(close, pd.Series) \
        else pd.Series(close).dropna()
    if len(s) < 65 or not macro_series:
        return 0.0, [], ["데이터 부족"], []
    sens = macro_sensitivity(s, macro_series, transforms or {})
    if sens.empty:
        return 0.0, [], ["매크로 민감도를 계산하지 못했습니다"], []
    contribs, reasons, cautions = [], [], []
    # iterrows는 행마다 Series를 만들어 백테스트에서 느렸다. 열 단위로 읽는다.
    for label, beta_v, r2_v in zip(sens["매크로"], sens["베타"], sens["R²"]):
        if float(r2_v) < 0.05:
            continue
        _m = macro_series[label]
        series = (_m.to_numpy(dtype=float) if isinstance(_m, pd.Series)
                  else np.asarray(_m, dtype=float))
        series = series[~np.isnan(series)]
        if len(series) < 21:
            continue
        if (transforms or {}).get(label) == "diff":
            change = float(series[-1] - series[-21])
        else:
            prev = float(series[-21])
            change = float(series[-1] / prev - 1) if prev != 0 else 0.0
        expected = float(beta_v) * change * 100  # %p 단위 기대 수익률
        contribs.append((label, float(beta_v), float(r2_v), change, expected))
    if not contribs:
        return 0.0, [], ["매크로와 연관성이 약합니다(R² < 0.05)"], []
    total_expected = float(np.clip(sum(c[4] for c in contribs), -10, 10))
    score = float(np.clip(50 + 5 * total_expected, 0, 100))
    top = sorted(contribs, key=lambda c: abs(c[4]), reverse=True)[:2]
    for label, beta, r2, change, expected in top:
        unit = "p" if (transforms or {}).get(label) == "diff" else "%"
        direction = "상승" if change > 0 else "하락"
        if expected > 0.5:
            reasons.append(f"{label} {direction}({change:+.2f}{unit}) × 베타 {beta:.2f} → +{expected:.1f}%p 기대")
        elif expected < -0.5:
            cautions.append(f"{label} {direction}({change:+.2f}{unit}) × 베타 {beta:.2f} → {expected:.1f}%p 부담")
    if total_expected > 3:
        reasons.append(f"매크로 방향과 종목이 잘 맞음(기대 +{total_expected:.1f}%p)")
    elif total_expected < -3:
        cautions.append(f"매크로 방향이 종목에 불리함(기대 {total_expected:.1f}%p)")
    return score, reasons, cautions, contribs

def bucket_rs_score(close: pd.Series, bench_close: pd.Series) -> tuple:
    """상대강도 전략 점수 0~100 + 근거/주의 (2주~1달 horizon).

    지수 대비 초과수익이 이어지는 종목은 단기 추세가 강하다는 뜻이다.
    - 1개월 지수 대비 초과수익 40점(-5%p→0점, +10%p→40점)
    - 3개월 지수 대비 초과수익 30점(-10%p→0점, +20%p→30점)
    - 최근 120일 고점 근접도 30점(고점 대비 -20%→0점, 고점→30점)
    벤치마크는 시장 지수(미국 S&P500, 한국 KOSPI)다. 가격만 쓰므로
    과거 시점 데이터로 그대로 백테스트할 수 있다."""
    if close is None or bench_close is None:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    s = (close.to_numpy(dtype=float) if isinstance(close, pd.Series)
         else np.asarray(close, dtype=float))
    b = (bench_close.to_numpy(dtype=float)
         if isinstance(bench_close, pd.Series)
         else np.asarray(bench_close, dtype=float))
    s, b = s[~np.isnan(s)], b[~np.isnan(b)]
    if len(s) < 65 or len(b) < 65:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    reasons, cautions = [], []
    score = 0.0
    def _excess(days):
        if len(s) <= days or len(b) <= days:
            return np.nan
        return float((s[-1] / s[-days - 1] - 1)
                     - (b[-1] / b[-days - 1] - 1))
    e1, e3 = _excess(21), _excess(63)
    if not np.isnan(e1):
        score += float(np.clip((e1 + 0.05) / 0.15, 0, 1)) * 40
        if e1 >= 0.03:
            reasons.append(f"1개월 지수 대비 +{e1*100:.1f}%p 초과")
        elif e1 <= -0.03:
            cautions.append(f"1개월 지수 대비 {e1*100:.1f}%p 부진")
    if not np.isnan(e3):
        score += float(np.clip((e3 + 0.10) / 0.30, 0, 1)) * 30
        if e3 >= 0.10:
            reasons.append(f"3개월 지수 대비 +{e3*100:.1f}%p 초과")
    high120 = float(s[-120:].max())
    prox = float(s[-1] / high120) if high120 > 0 else np.nan
    if not np.isnan(prox):
        score += float(np.clip((prox - 0.80) / 0.20, 0, 1)) * 30
        if prox >= 0.97:
            reasons.append("120일 고점 근접(신고가권)")
        elif prox <= 0.80:
            cautions.append(f"120일 고점 대비 {(prox-1)*100:.0f}% 아래")
    return float(np.clip(score, 0, 100)), reasons, cautions

def bucket_rebound_score(close: pd.Series) -> tuple:
    """낙폭과대 반등 전략 점수 0~100 + 근거/주의 (2주~1달 horizon).

    한 달간 과하게 빠졌다가 단기 반등 신호가 나오는 종목을 고른다.
    - 1개월 낙폭 35점(-12% 부근이 최고, -30% 이하·0% 부근은 낮음)
    - 최근 5일 반등 25점(-2%→0점, +8%→25점)
    - RSI 25점(25~45 과매도 회복 구간이 최고, 55 초과는 이미 반등)
    - 20일 이평 괴리 15점(-8~-1% 구간이 최고)
    3개월 -40% 이하 추세 붕괴 종목은 점수를 0.6배로 깎는다
    (떨어지는 칼날 방지). 가격만 쓰므로 백테스트 가능하다."""
    if close is None:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    s = (close.to_numpy(dtype=float) if isinstance(close, pd.Series)
         else np.asarray(close, dtype=float))
    s = s[~np.isnan(s)]
    if len(s) < 65:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    reasons, cautions = [], []
    def _ret(days):
        return float(s[-1] / s[-days - 1] - 1) if len(s) > days else np.nan
    r1, r5, r3 = _ret(21), _ret(5), _ret(63)
    score = 0.0
    if not np.isnan(r1):
        score += float(np.clip(1 - abs(r1 + 0.12) / 0.18, 0, 1)) * 35
        if -0.25 <= r1 <= -0.05:
            reasons.append(f"1개월 {r1*100:.1f}% 낙폭(과매도 후보)")
        elif r1 > -0.02:
            cautions.append("최근 낙폭이 작아 반등 여지 제한적")
        elif r1 < -0.30:
            cautions.append(f"1개월 {r1*100:.1f}% 급락 중 — 추가 하락 주의")
    if not np.isnan(r5):
        score += float(np.clip((r5 + 0.02) / 0.10, 0, 1)) * 25
        if r5 >= 0.03:
            reasons.append(f"최근 5일 +{r5*100:.1f}% 반등 시작")
    rsi = rsi_value(s)
    if not np.isnan(rsi):
        if 25 <= rsi <= 45:
            score += 25; reasons.append(f"RSI {rsi:.0f} 과매도 회복 구간")
        elif rsi < 25:
            score += 10; cautions.append(f"RSI {rsi:.0f} 과매도 지속 중")
        elif rsi <= 55:
            score += 15
        else:
            score += 5; cautions.append(f"RSI {rsi:.0f} 이미 반등한 구간")
    ma20 = float(s[-20:].mean())
    gap = float(s[-1] / ma20 - 1) if ma20 > 0 else np.nan
    if not np.isnan(gap):
        if -0.08 <= gap <= -0.01:
            score += 15; reasons.append(f"20일 이평 대비 {gap*100:.1f}% 아래")
        elif gap > 0:
            score += 8
        elif gap < -0.12:
            score += 5; cautions.append(f"20일 이평 대비 {gap*100:.0f}% 괴리 큼")
        else:
            score += 10
    if not np.isnan(r5) and r5 <= 0:
        # 낙폭만 크고 반등 신호가 없으면 아직 떨어지는 중이다.
        score *= 0.7
        cautions.append("최근 5일 반등 신호 없음 — 감점 적용")
    if not np.isnan(r3) and r3 <= -0.40:
        score *= 0.6
        cautions.append(f"3개월 {r3*100:.0f}% 추세 붕괴 가능 — 감점 적용")
    return float(np.clip(score, 0, 100)), reasons, cautions

def bucket_breakout_score(window: pd.DataFrame) -> tuple:
    """신고가 돌파 전략 점수 0~100 + 근거/주의 (2주~1달 horizon).

    120일 고점을 돌파·근접한 종목이 거래량을 동반하면 추세 지속
    가능성이 높다는 가설이다. 2026-12-23 후보 평가(10년·구간 분리)에서
    전체·최근 3년·이전·전반·후반 모든 구간이 벤치마크를 이겨 채택했다.
    - 120일 고점 근접도 35점(고점 대비 -8%→0점, 고점→35점)
    - 거래량 동반 25점(당일 거래량/20일 평균 0.8배→0점, 2배→25점)
    - 1개월 모멘텀 25점(-5%→0점, +15%→25점)
    - RSI 15점(50~75 강세 구간 최고, 80 초과 과매수 감점)"""
    if window is None or window.empty or "Close" not in window.columns:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    s = window["Close"].to_numpy(dtype=float)
    s = s[~np.isnan(s)]
    if len(s) < 65:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    reasons, cautions = [], []
    score = 0.0
    high120 = float(s[-120:].max())
    prox = float(s[-1] / high120) if high120 > 0 else np.nan
    if not np.isnan(prox):
        score += float(np.clip((prox - 0.92) / 0.08, 0, 1)) * 35
        if prox >= 0.995:
            reasons.append("120일 신고가 돌파권")
        elif prox >= 0.97:
            reasons.append("120일 고점 근접")
        elif prox <= 0.92:
            cautions.append(f"120일 고점 대비 {(prox-1)*100:.0f}% 아래")
    rvol = np.nan
    if "Volume" in window.columns:
        vol = np.nan_to_num(window["Volume"].to_numpy(dtype=float), nan=0.0)
        vol = vol[-len(s):] if len(vol) >= len(s) else vol
        if len(vol) >= 20 and vol[-20:].mean() > 0:
            rvol = float(vol[-1] / vol[-20:].mean())
    if not np.isnan(rvol):
        score += float(np.clip((rvol - 0.8) / 1.2, 0, 1)) * 25
        if rvol >= 1.5:
            reasons.append(f"거래량 동반({rvol:.1f}배)")
    else:
        cautions.append("거래량 데이터 부족")
    r1 = float(s[-1] / s[-22] - 1) if len(s) > 21 else np.nan
    if not np.isnan(r1):
        score += float(np.clip((r1 + 0.05) / 0.20, 0, 1)) * 25
        if r1 >= 0.05:
            reasons.append(f"1개월 +{r1*100:.1f}% 모멘텀")
    rsi = rsi_value(s)
    if not np.isnan(rsi):
        if 50 <= rsi <= 75:
            score += 15; reasons.append(f"RSI {rsi:.0f} 강세 구간")
        elif rsi > 80:
            score += 5; cautions.append(f"RSI {rsi:.0f} 과매수 — 돌파 실패 주의")
        elif rsi < 40:
            score += 5
        else:
            score += 10
    return float(np.clip(score, 0, 100)), reasons, cautions

def bucket_volsurge_score(window: pd.DataFrame) -> tuple:
    """거래량 급증 전략 점수 0~100 + 근거/주의 (2주~1달 horizon).

    최근 5일 평균 거래량이 60일 평균 대비 급증하고 가격이 같은 방향으로
    움직이면 수급 전환 신호로 본다. 2026-12-23 후보 평가(10년·구간
    분리)에서 모든 구간이 벤치마크를 이겨 채택했으나, 백테스트 수치가
    비용 미반영 영향을 가장 크게 받는 전략이다(2026-12-28 시점 모집단
    적용 전 수치는 생존 편향으로 부풀려져 있었다). 화면 캡션의 한계를 반드시 함께 읽어야 한다.
    - 거래량 급증 35점(5일/60일 평균 1배→0점, 3배→35점)
    - 가격 방향 35점(최근 5일 -2%→0점, +10%→35점)
    - CMF20 30점(-0.1→0점, +0.2→30점)"""
    if window is None or window.empty or "Close" not in window.columns:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    s = window["Close"].to_numpy(dtype=float)
    s = s[~np.isnan(s)]
    if len(s) < 65:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    reasons, cautions = [], []
    score = 0.0
    ratio = np.nan
    if "Volume" in window.columns:
        vol = np.nan_to_num(window["Volume"].to_numpy(dtype=float), nan=0.0)
        if len(vol) >= 60 and vol[-60:].mean() > 0:
            ratio = float(vol[-5:].mean() / vol[-60:].mean())
    if not np.isnan(ratio):
        score += float(np.clip((ratio - 1.0) / 2.0, 0, 1)) * 35
        if ratio >= 1.8:
            reasons.append(f"최근 5일 거래량 {ratio:.1f}배 급증")
    else:
        cautions.append("거래량 데이터 부족")
    r5 = float(s[-1] / s[-6] - 1) if len(s) > 5 else np.nan
    if not np.isnan(r5):
        score += float(np.clip((r5 + 0.02) / 0.12, 0, 1)) * 35
        if r5 >= 0.03:
            reasons.append(f"최근 5일 +{r5*100:.1f}% 상승 동반")
        elif r5 <= -0.03:
            cautions.append(f"거래량 급증 속 최근 5일 {r5*100:.1f}% 하락")
    cmf = flow_summary_fast(window).get("CMF20", np.nan)
    if cmf is not None and not np.isnan(cmf):
        score += float(np.clip((cmf + 0.1) / 0.3, 0, 1)) * 30
        if cmf > 0.1:
            reasons.append(f"자금 유입 우세(CMF +{cmf:.2f})")
        elif cmf < -0.1:
            cautions.append(f"자금 유출 우세(CMF {cmf:.2f})")
    return float(np.clip(score, 0, 100)), reasons, cautions

def bucket_lowvol_score(close: pd.Series) -> tuple:
    """저변동 방어 전략 점수 0~100 + 근거/주의 (2주~1달 horizon).

    변동성이 낮으면서 추세가 양수인 종목은 급락 구간에서 낙폭이
    작다는 가설이다. 2026-12-23 후보 평가(10년)에서 누적 수익률은
    벤치마크와 비슷했지만 최대 낙폭이 전략 중 가장 작아 방어용으로
    채택했다. 강세장에서는 시장을 따라가지 못할 수 있다.
    - 저변동 45점(60일 연환산 변동성 15% 이하→45점, 45%→0점)
    - 추세 35점(3개월 수익률 -10%→0점, +20%→35점)
    - 낙폭 방어 20점(120일 고점 대비 -5% 이내→20점, -25%→0점)"""
    if close is None:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    s = (close.to_numpy(dtype=float) if isinstance(close, pd.Series)
         else np.asarray(close, dtype=float))
    s = s[~np.isnan(s)]
    if len(s) < 65:
        return 0.0, [], ["데이터 부족(65일 미만)"]
    reasons, cautions = [], []
    score = 0.0
    rets = s[1:] / s[:-1] - 1
    vol = float(np.nanstd(rets[-60:], ddof=1) * np.sqrt(252)) \
        if len(rets) >= 60 else np.nan
    if not np.isnan(vol):
        score += float(np.clip((0.45 - vol) / 0.30, 0, 1)) * 45
        if vol <= 0.20:
            reasons.append(f"낮은 변동성(연 {vol*100:.0f}%)")
        elif vol >= 0.45:
            cautions.append(f"변동성 높음(연 {vol*100:.0f}%)")
    r3 = float(s[-1] / s[-64] - 1) if len(s) > 63 else np.nan
    if not np.isnan(r3):
        score += float(np.clip((r3 + 0.10) / 0.30, 0, 1)) * 35
        if r3 >= 0.05:
            reasons.append(f"3개월 +{r3*100:.1f}% 추세")
        elif r3 <= -0.10:
            cautions.append(f"3개월 {r3*100:.1f}% 하락 추세")
    w = s[-120:]
    dd = float(w[-1] / w.max() - 1)
    score += float(np.clip((dd + 0.25) / 0.20, 0, 1)) * 20
    if dd >= -0.05:
        reasons.append("120일 고점 대비 낙폭 작음")
    elif dd <= -0.25:
        cautions.append(f"120일 고점 대비 {dd*100:.0f}% 낙폭")
    return float(np.clip(score, 0, 100)), reasons, cautions

def _bucket_score_window(bucket: str, window: pd.DataFrame,
                         macro_window: dict, regime_score,
                         bench_window=None) -> tuple:
    """백테스트용: 한 종목의 OHLCV 윈도우(최소 65일)에서 버킷 점수.
    window에 Volume이 없으면 수급 버킷은 종가만으로 0점에 가깝게 나온다."""
    if window is None or window.empty or len(window) < 65 or "Close" not in window.columns:
        return 0.0, [], ["데이터 부족"]
    close = window["Close"]
    if bucket == "기술적":
        return bucket_technical_score(close)
    if bucket == "시황":
        try:
            summ = flow_summary_fast(window)
        except Exception:
            summ = {}
        m = daily_pick_metrics(close, summ, None)
        if m is None:
            return 0.0, [], ["데이터 부족"]
        return bucket_flow_score(m, regime_score)
    if bucket == "매크로":
        # macro_window 키는 MACRO_DICT 키(예: "미국 10년물 국채금리")다.
        # transforms 키도 같은 이름이어야 금리는 변화폭(diff)으로 본다.
        # macro_window 키는 화면 라벨(DAILY_BUCKET_MACRO 키)이다.
        # 예전에는 MACRO_DICT 키로 transforms를 넘겨 금리 diff 변환이
        # 적용되지 않고 변화율로 계산됐다.
        score, reasons, cautions, _ = bucket_macro_score(
            close, macro_window, {"미국 10년물 금리": "diff"})
        return score, reasons, cautions
    if bucket == "상대강도":
        return bucket_rs_score(close, bench_window)
    if bucket == "낙폭과대 반등":
        return bucket_rebound_score(close)
    if bucket == "신고가 돌파":
        return bucket_breakout_score(window)
    if bucket == "거래량 급증":
        return bucket_volsurge_score(window)
    if bucket == "저변동 방어":
        return bucket_lowvol_score(close)
    return 0.0, [], ["알 수 없는 버킷"]

# 백테스트 상세보기용 규칙 설명. 점수 산식은 위 bucket_*_score 함수와
# 같은 내용을 사람이 검증할 수 있게 적은 것이다. 산식을 바꾸면 여기도 바꿀 것.
BUCKET_RULE_DETAIL = {
    "기술적": ("점수 100점 = 1개월 수익률 40점(-10%→0점, +15%→40점 선형) + "
               "3개월 수익률 25점(-20%→0점, +30%→25점) + 20일 이평 위 8점 + "
               "60일 이평 위 7점 + RSI 20점(40~70이면 20점, 70 초과·30 미만이면 5점, "
               "그 외 12점). 데이터 65거래일 미만이면 0점."),
    "시황": ("점수 100점 = 수급 70점(CMF20 양수 17~25점, MFI14 40~70이면 20점, "
             "거래량 20일 평균 대비 1배 초과 10점·1.5배 초과 15점, OBV 상승 10점) + "
             "레짐 적합 30점. 백테스트에서는 리밸런싱 시점의 과거 레짐 점수"
             "(탭2와 같은 10개 팩터, 252일 z-score)를 써서 Risk-Off(<45)면 "
             "저변동성·배당, Risk-On(≥55)이면 모멘텀에 가점한다. 오늘의 추천은 "
             "현재 레짐 점수를 쓴다."),
    "매크로": ("종목 수익률을 매크로 5개(미국 10년물 금리·달러 인덱스·VIX·WTI 선물·"
               "반도체 SOX) 변화에 각각 단변량 회귀해 베타를 구하고, R²≥0.05인 "
               "매크로만 남긴다. 기대 수익률 = Σ 베타 × 최근 20일 매크로 변화(%p), "
               "점수 = 50 + 5 × 기대 수익률(-10%p→0점, +10%p→100점)."),
    "상대강도": ("점수 100점 = 1개월 지수 대비 초과수익 40점(-5%p→0점, +10%p→40점) + "
               "3개월 초과수익 30점(-10%p→0점, +20%p→30점) + 최근 120일 고점 "
               "근접도 30점(고점 대비 -20%→0점, 고점→30점). 벤치마크 지수는 "
               "미국 종목 S&P500, 한국 종목 KOSPI다. 오늘 추천과 백테스트 모두 "
               "같은 시장 지수를 쓴다."),
    "낙폭과대 반등": ("점수 100점 = 1개월 낙폭 35점(-12% 부근 최고, -30% 이하·0% 부근은 "
                   "낮음) + 최근 5일 반등 25점(-2%→0점, +8%→25점) + RSI 25점"
                   "(25~45 과매도 회복 구간 최고, 55 초과 5점) + 20일 이평 괴리 "
                   "15점(-8~-1% 구간 최고). 3개월 수익률 -40% 이하이면 추세 붕괴 "
                   "가능성으로 총점을 0.6배로 깎는다."),
    "신고가 돌파": ("점수 100점 = 120일 고점 근접도 35점(고점 대비 -8%→0점, 고점→35점) + "
                  "거래량 동반 25점(당일/20일 평균 0.8배→0점, 2배→25점) + "
                  "1개월 모멘텀 25점(-5%→0점, +15%→25점) + RSI 15점"
                  "(50~75이면 15점, 80 초과 5점)."),
    "거래량 급증": ("점수 100점 = 거래량 급증 35점(최근 5일 평균/60일 평균 1배→0점, "
                  "3배→35점) + 가격 방향 35점(최근 5일 -2%→0점, +10%→35점) + "
                  "CMF20 30점(-0.1→0점, +0.2→30점). 거래비용 미반영 영향을 "
                  "가장 크게 받는다."),
    "저변동 방어": ("점수 100점 = 저변동 45점(60일 연환산 변동성 15% 이하→45점, "
                  "45%→0점) + 추세 35점(3개월 수익률 -10%→0점, +20%→35점) + "
                  "낙폭 방어 20점(120일 고점 대비 -5% 이내→20점, -25%→0점)."),
}

# 추천종목 전략 정의 (2026-12-23 개편): horizon은 앞으로 2주~1달.
# 전략을 추가·변경·삭제하면 STRATEGY_HISTORY에 기록을 남기고,
# 전략 수는 최소 5개를 유지한다(사용자 지시). 연금 ETF는 별도 섹션이라
# 기존 3개 방법론(기술적/시황/매크로)을 유지한다.
STRATEGY_DEFS = [
    {"이름": "기술적",
     "규칙": "2~4주 추세·모멘텀·RSI·이평 배열로 고른다. RSI 40~70 적정 구간에 가점.",
     "한계": "추세가 꺾이는 국면에서는 고점 매수가 될 수 있다."},
    {"이름": "시황",
     "규칙": "현재 레짐(Risk-On/Off)에 맞는 수급 종목. CMF·MFI·거래량 급증·OBV + 레짐 적합. 한국 종목은 네이버 실수급으로 교차확인한다.",
     "한계": "수급은 가격·거래량 프록시라 실제 투자자 매매와 다를 수 있다(한국 추천은 실수급 대조 제공)."},
    {"이름": "매크로",
     "규칙": "종목의 매크로 민감도(베타) × 최근 20일 매크로 방향이 맞는 종목.",
     "한계": "과거 베타가 앞으로도 유지된다는 보장이 없고, 매크로 방향이 바뀌면 불리해진다."},
    {"이름": "상대강도",
     "규칙": "지수(S&P500/KOSPI) 대비 1·3개월 초과수익과 120일 고점 근접도로 고른다.",
     "한계": "이미 많이 오른 종목이 뽑혀 단기 과열·되돌림에 취약할 수 있다."},
    {"이름": "낙폭과대 반등",
     "규칙": "1개월 과낙폭 후 5일 반등·RSI 회복 신호가 나오는 종목을 고른다. 3개월 -40% 이하 추세 붕괴 종목은 감점한다.",
     "한계": "하락 이유가 실적·악재이면 반등 없이 더 빠질 수 있다(떨어지는 칼날)."},
    {"이름": "신고가 돌파",
     "규칙": "120일 고점 돌파·근접 + 거래량 동반 + 1개월 모멘텀으로 고른다. RSI 80 초과는 과매수로 감점한다.",
     "한계": "돌파가 실패하면 고점 매수가 되고, 상대강도 전략과 종목이 겹칠 수 있다."},
    {"이름": "거래량 급증",
     "규칙": "최근 5일 평균 거래량이 60일 평균 대비 급증하고 가격·CMF가 같은 방향인 종목을 고른다.",
     "한계": "거래비용 미반영 영향을 가장 크게 받는다. 뉴스성 급증은 되돌림이 빠를 수 있다."},
    {"이름": "저변동 방어",
     "규칙": "변동성이 낮고 추세가 양수이며 고점 대비 낙폭이 작은 종목을 고른다.",
     "한계": "강세장에서는 시장을 따라가지 못할 수 있고, 누적 수익률은 벤치마크와 비슷한 수준이었다(방어 목적)."},
]
STRATEGY_NAMES = [d["이름"] for d in STRATEGY_DEFS]
STRATEGY_HORIZON = "앞으로 2주~1달"

# 전략 변경 히스토리: 전략을 바꿀 때마다 맨 위에 한 줄 추가한다.
# (날짜, 전략, 변경 내용, 이유)
STRATEGY_HISTORY = [
    {"날짜": "2026-12-28", "전략": "전체",
     "변경 내용": "백테스트 모집단 교체 주기를 연 1회(직전 연말)에서 "
                 "반월(매월 월중·월말)로 촘촘하게 변경: 선정일 이하 "
                 "가장 최근 스냅샷의 시총 상위 국내100+해외100 안에서만 "
                 "선정한다(2015-12~2026-11 스냅샷 264개). 국내는 KRX "
                 "전종목 시세 임의일 조회, 해외는 CompaniesMarketCap "
                 "종목별 시총 시리즈(2015~2019 월별, 2020년 이후 주별 "
                 "포인트)로 만들었고, 후보 풀을 기존 연말 합집합+현재 "
                 "상위+S&P500 역대 구성종목으로 넓혔다. 연말 모집단에만 "
                 "없던 월중 진입 종목(예: MRNA 2021년 여름, XYZ·ABNB·"
                 "ZM 등)이 모집단에 들어오고, 약해진 종목은 반월 안에 "
                 "빠진다. CMC에 없는 피인수 4종목은 가격×주식수로 "
                 "복원, 시총 과대 종목 FMX·KOF 제외. 연말 모집단 방식 "
                 "수치와 직접 비교할 수 없다",
     "이유": "사용자 지적: 연말에 이미 강해진 기업들로 모집단이 고정돼 "
            "다음 1년 내내 적용되면 새로 강해지는 기업은 진입 못 하고 "
            "약해진 기업이 남아 결과가 나빠질 수밖에 없다. 선정 시점 "
            "기준으로 모집단을 갱신하는 방식으로 해결"},
    {"날짜": "2026-12-28", "전략": "전체",
     "변경 내용": "백테스트 모집단을 연도별 시점(point-in-time) 모집단으로 교체: "
                 "각 연도는 직전 연말 시총 상위 국내 100(KRX 전종목 시세, "
                 "코스피+코스닥 보통주) + 해외 100(미국 상장·ADR, "
                 "StockAnalysis 연말 시총) 안에서만 선정하고 연도가 바뀌면 "
                 "모집단을 교체한다(2015~2025년말 스냅샷). 상장폐지·피인수 "
                 "종목 가격은 야후에 없어 KRX·Sina 원본을 파일로 보존해 "
                 "포함했다(합병 대가는 마지막 종가 이후 미반영). 함께 "
                 "벤치마크·포트폴리오 달력 불일치 버그를 수정했다: 기존 "
                 "벤치마크는 정규화 레벨을 평균내 휴장일이 다른 날 12~16% "
                 "점프가 생겼고, 포트폴리오는 상대 시장 휴장일 다음날 "
                 "수익률이 누락되고 한쪽 시장만 거래하는 날 비중이 "
                 "재정규화로 증폭됐다. 벤치마크는 일별 50/50 수익률 "
                 "복리(가격지수, 배당·환율 미반영), 포트폴리오는 ffill 후 "
                 "수익률·동일비중 고정으로 바꿨다. 이전 백테스트·벤치마크 "
                 "수치는 현재 유니버스 생존 편향과 이 왜곡으로 오염돼 "
                 "새 수치와 직접 비교할 수 없다",
     "이유": "사용자 지시: 회계연도별 시총 상위 200 모집단으로 생존편향 제거. "
            "완전 제거는 아니며 연 1회 교체·해외 경계 종목 누락 가능성·"
            "합병 대가 미반영 한계가 남아 캡션에 명시"},
    {"날짜": "2026-12-23", "전략": "전체",
     "변경 내용": "백테스트 기간 3년 → 10년 연장(2주 간격 리밸런싱 유지, 약 259개 기간), "
                 "구간별 성과(전체/최근 3년/이전/전반/후반) 표시, 상장 후 종가 "
                 "65거래일 미만 종목은 그 구간 선정에서 제외. 후보 전략 5개"
                 "(신고가 돌파·변동성 조정 모멘텀·거래량 급증·이평 눌림목·"
                 "저변동 방어)를 10년 구간 분리로 평가해 신고가 돌파·거래량 "
                 "급증·저변동 방어 3개를 채택(전략 5개 → 8개), 변동성 조정 "
                 "모멘텀·이평 눌림목은 최근 3년 구간에만 성과가 몰리고 이전 "
                 "구간이 벤치마크에 못 미쳐 탈락. 기존 5개 재평가: 전부 전체 "
                 "기간 벤치마크를 이겼으나 시황은 최근 3년 구간이 약화돼 "
                 "관찰 대상으로 기록(삭제하지 않음). 채택·탈락 판단에 쓴 "
                 "평가 수치는 FRED 매크로(금리·스프레드 등)를 받지 못한 "
                 "로컬 환경 평가값이라, 라이브 비교표 수치와 다를 수 있다"
                 "(예: 시황 최근 3년 승률은 로컬 평가 49%, 라이브 54%로 "
                 "확인됨 — 화면 판단은 라이브 비교표 기준). 데일리 탭은 "
                 "10년 백테스트를 자동 계산하지 않고 요약만 보여주며 상세는 "
                 "추천종목 탭 버튼으로 불러온다(연금 ETF 백테스트는 3년 유지)",
     "이유": "사용자 지시: 전략을 계속 찾아 구성하고 백테스팅 기간을 최소 10년으로 "
            "연장. 과최적화 방지를 위해 한 구간에서만 튀는 후보는 채택하지 않음. "
            "현재 유니버스를 10년 과거에 적용하는 생존 편향이 훨씬 커져 캡션 강화"},
    {"날짜": "2026-12-23", "전략": "전체",
     "변경 내용": "전략 3개(기술적/시황/매크로) → 5개로 확대(상대강도·낙폭과대 반등 신설), "
                 "선정 horizon을 앞으로 2주~1달로 명시, 백테스트 리밸런싱을 월말 → "
                 "2주 간격(10거래일)으로 변경, 추천종목 전용 탭 신설·데일리 탭 추천 간추림",
     "이유": "사용자 지시: 데일리 추천 간추림, 2주~1달 유망 종목 선정, 전략 최소 5개 유지, "
            "변경 히스토리 기록. 밸류에이션 전략은 현재 시점 정보로 과거를 백테스트할 수 "
            "없어 제외하고 가격·수급·매크로만으로 검증 가능한 전략으로 구성"},
    {"날짜": "2026-12-17", "전략": "전체",
     "변경 내용": "추천 유니버스를 국내·해외 시총 상위 각 100종목으로 확대(기존 각 15종목)",
     "이유": "사용자 지시. 현재 유니버스를 과거에 적용하는 생존 편향이 커져 캡션 강화"},
    {"날짜": "2026-12-11", "전략": "기술적/시황/매크로",
     "변경 내용": "전략 버킷 3개 신설(기술적 모멘텀, 시황·수급+레짐 적합, 매크로 베타), "
                 "월말 리밸런싱·동일비중 상위 5종목·3년 백테스트 도입",
     "이유": "추천을 뭉뚱그리지 않고 전략별 근거와 백테스트를 함께 보여주기 위함"},
]

def _macro_scores_matrix(frames, names, window_end, macro_window,
                         transforms=None) -> dict:
    """매크로 버킷 점수를 전 종목 행렬 연산으로 한 번에 계산한다.

    bucket_macro_score를 종목마다 호출하면 백테스트에서 월말×200종목
    회귀가 반복돼 매크로 버킷만 7초 넘게 걸렸다(합성 200종목 기준).
    산식은 같다: 종목별 최근 252행 윈도우, 매크로별 단변량 베타,
    R²(소수 3자리 반올림)≥0.05인 매크로만, 기대수익률=Σ 반올림한
    베타×최근 20일 매크로 변화(%p), 점수=50+5×기대(-10~10%p 클립).
    거래일 달력이 다른 종목은 결측 행을 마스크로 제외해, 종목 자체
    거래일만으로 계산하던 기존 방식과 같은 관측 쌍을 쓴다."""
    transforms = transforms or {}
    closes = {}
    for k in names:
        f = frames[k]
        pos = f.index.searchsorted(window_end, side="right")
        w = f.iloc[max(0, pos - 252):pos]
        closes[k] = pd.Series(w["Close"]).dropna().astype(float) \
            if "Close" in w.columns else pd.Series(dtype=float)
    prices = pd.DataFrame(closes).sort_index()
    if prices.empty:
        return {k: 0.0 for k in names}
    obs = prices.notna().to_numpy()
    obs_count = obs.sum(axis=0)
    filled = prices.ffill().to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        rets = np.vstack([np.full((1, filled.shape[1]), np.nan),
                          filled[1:] / filled[:-1] - 1])
    # 종목 자체 거래일이고 직전 관측이 있을 때만 수익률 관측으로 친다
    # (휴장일 행의 0% 수익률을 회귀에 넣지 않기 위해서다).
    prior_obs = np.vstack([np.zeros((1, filled.shape[1]), dtype=bool),
                           np.cumsum(obs, axis=0)[:-1] > 0])
    y_valid = obs & prior_obs & ~np.isnan(rets)
    y0 = np.where(y_valid, rets, 0.0)
    expected = np.zeros(len(names))
    has_contrib = np.zeros(len(names), dtype=bool)
    for label, series in (macro_window or {}).items():
        s = pd.Series(series).dropna().astype(float)
        if len(s) < 30:
            continue
        vals = s.to_numpy(dtype=float)
        change = np.full(len(vals), np.nan)
        if transforms.get(label) == "diff":
            change[1:] = np.diff(vals)
        else:
            with np.errstate(invalid="ignore", divide="ignore"):
                change[1:] = vals[1:] / vals[:-1] - 1
        x = pd.Series(change, index=s.index).reindex(prices.index) \
            .to_numpy(dtype=float)
        x_valid = ~np.isnan(x)
        if len(vals) < 21:
            continue
        if transforms.get(label) == "diff":
            change20 = float(vals[-1] - vals[-21])
        else:
            prev = float(vals[-21])
            change20 = float(vals[-1] / prev - 1) if prev != 0 else 0.0
        mask = y_valid & x_valid[:, None]
        n = mask.sum(axis=0).astype(float)
        x0 = np.where(x_valid, x, 0.0)
        sx = (mask * x0[:, None]).sum(axis=0)
        sy = (mask * y0).sum(axis=0)
        sxx = (mask * (x0 ** 2)[:, None]).sum(axis=0)
        syy = (mask * y0 ** 2).sum(axis=0)
        sxy = (mask * x0[:, None] * y0).sum(axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            cxx = sxx - sx ** 2 / n
            cyy = syy - sy ** 2 / n
            cxy = sxy - sx * sy / n
            beta = np.where(cxx > 0, cxy / np.where(cxx > 0, cxx, 1), np.nan)
            corr = np.where((cxx > 0) & (cyy > 0),
                            cxy / np.sqrt(np.where((cxx > 0) & (cyy > 0),
                                                   cxx * cyy, 1)), np.nan)
        # 기존 macro_sensitivity와 같은 반올림: 베타 4자리, R² 3자리
        beta_r = np.round(beta, 4)
        r2_r = np.round(corr ** 2, 3)
        ok = (n >= 30) & (cxx > 0) & (r2_r >= 0.05) & ~np.isnan(beta_r)
        expected = expected + np.where(ok, beta_r * change20 * 100, 0.0)
        has_contrib |= ok
    scores = {}
    for j, k in enumerate(names):
        if obs_count[j] < 65 or not has_contrib[j]:
            scores[k] = 0.0
        else:
            total = float(np.clip(expected[j], -10, 10))
            scores[k] = float(np.clip(50 + 5 * total, 0, 100))
    return scores

def backtest_segment_stats(monthly_rows, end_date=None,
                           exact_total=None, exact_bench=None) -> list:
    """보유 기간별 수익률 기록 -> 구간별 성과 (전체/최근 3년/이전/전반/후반).

    10년 백테스트는 특정 구간(예: 최근 강세장)에만 통한 전략인지
    나눠 봐야 한다. 구간 누적은 기간 수익률을 복리로 이은 값이고,
    승률은 전략 수익률이 양수인 기간 비율, 벤치마크 누적도 같은
    구간 기간 수익률의 복리다. monthly_rows는 bucket_backtest의
    monthly_detail 행(dict 목록 또는 DataFrame)이다."""
    if monthly_rows is None:
        return []
    rows = (monthly_rows.to_dict("records")
            if isinstance(monthly_rows, pd.DataFrame) else list(monthly_rows))
    rows = [r for r in rows if r.get("버킷 수익률(%)") is not None
            and not pd.isna(r.get("버킷 수익률(%)"))]
    if not rows:
        return []
    end = pd.Timestamp(end_date) if end_date else pd.Timestamp(
        rows[-1].get("보유 종료일") or rows[-1]["리밸런싱일"])
    recent_cut = end - pd.Timedelta(days=3 * 365)
    half = len(rows) // 2
    groups = [
        ("전체 기간", rows),
        ("최근 3년", [r for r in rows
                      if pd.Timestamp(r["리밸런싱일"]) > recent_cut]),
        ("최근 3년 이전", [r for r in rows
                           if pd.Timestamp(r["리밸런싱일"]) <= recent_cut]),
        ("전반 절반", rows[:half]),
        ("후반 절반", rows[half:]),
    ]
    out = []
    for label, seg in groups:
        if not seg:
            continue
        cum = float(np.prod([1 + r["버킷 수익률(%)"] / 100 for r in seg]) - 1)
        bench_vals = [r["벤치마크 수익률(%)"] for r in seg
                      if r.get("벤치마크 수익률(%)") is not None
                      and not pd.isna(r.get("벤치마크 수익률(%)"))]
        bench_cum = (float(np.prod([1 + v / 100 for v in bench_vals]) - 1)
                     if bench_vals else np.nan)
        wins = sum(1 for r in seg if r["버킷 수익률(%)"] > 0)
        if label == "전체 기간" and exact_total is not None:
            # 기간 수익률이 소수 2자리로 반올림돼 있어 복리하면 요약
            # 누적과 조금 어긋난다. 전체 구간은 정확한 값으로 맞춘다.
            cum = float(exact_total)
            if exact_bench is not None:
                bench_cum = float(exact_bench)
        out.append({
            "구간": label,
            "시작": seg[0]["리밸런싱일"],
            "종료": seg[-1].get("보유 종료일", seg[-1]["리밸런싱일"]),
            "기간 수": len(seg),
            "누적 수익률(%)": round(cum * 100, 2),
            "승률(%)": round(wins / len(seg) * 100, 1),
            "벤치마크 누적(%)": (round(bench_cum * 100, 2)
                                 if not np.isnan(bench_cum) else np.nan),
            "초과(%p)": (round((cum - bench_cum) * 100, 2)
                         if not np.isnan(bench_cum) else np.nan),
        })
    return out

def pit_pool_at(snapshots, when):
    """선정일 이하 가장 최근 스냅샷의 (모집단 집합, 라벨).

    스냅샷은 [(날짜, 집합, 라벨)] 날짜순. 첫 스냅샷보다 이르면
    (빈 집합, None)을 돌려줘 미래 모집단을 쓰지 않는다."""
    import bisect
    dates = [s[0] for s in snapshots]
    pos = bisect.bisect_right(dates, pd.Timestamp(when)) - 1
    if pos < 0:
        return set(), None
    return snapshots[pos][1], snapshots[pos][2]

def bucket_backtest(ohlcv: dict, macro: dict, bucket: str,
                    regime_scores: pd.Series | None = None,
                    benchmark: pd.Series | None = None,
                    n: int = 5, years: int = 3,
                    rebalance: str = "monthly",
                    bench_by_name: dict | None = None,
                    universe_snapshots: list | None = None) -> dict | None:
    """버킷 규칙 백테스트 (시뮬레이션). 동일 비중, 상위 n종목.

    - rebalance="biweekly"면 2주 간격(10거래일, 주식 전략의 2주~1달
      horizon에 맞춤), "monthly"면 월말(연금 ETF) 리밸런싱이다.
    - 각 리밸런싱일, 그날까지의 데이터만으로 버킷 점수를 계산해 상위
      n종목을 골라 다음 리밸런싱일까지 동일 비중으로 보유한다
      (미래 데이터 사용 금지).
    - bench_by_name은 상대강도 전략용 종목별 시장 지수 시리즈다.
    - 비용·세금·슬리피지는 미반영. universe_snapshots가 있으면
      선정일 이하 가장 최근 반월 스냅샷(월중·월말 시총 상위
      국내100+해외100) 안에서만 선정한다(반월 시점 모집단,
      생존 편향·낡은 모집단 완화). 첫 스냅샷보다 이른 선정일은
      모집단이 없어 건너뛴다.
    - 가격 달력: 종목별 ffill 후 수익률을 구해 상대 시장 휴장일
      다음 거래일 움직임이 누락되지 않게 하고, 보유 비중은 기간
      내내 동일비중(1/n) 고정이다(결측 수익률은 0). 상장 전 구간은
      ffill로 가짜 가격을 만들지 않는다(첫 관측 전 NaN 유지).
      상장폐지 후에는 마지막 종가로 고정돼 0% 수익률로 처리되며
      합병 대가는 반영되지 않는다.
    - 반환: {"start","end","months","stats","equity"(정규화 100),
      "benchmark_equity", "holdings_last", "detail", "monthly_detail",
      "universe", "n_holdings"} — 데이터가 1년 미만이면 None.
    - detail은 리밸런싱×보유 종목 기록(점수·비중·종목 기간수익률·기여도),
      monthly_detail은 보유 기간별 버킷/벤치마크 수익률과 누적값이다.
      기여도는 일별 (전일 누적비율 × 비중 × 종목 수익률) 합이라
      종목별 기여도 합이 포트폴리오 기간수익률과 정확히 일치한다.
    - stats는 perf_stats + 월간 승률. 승률·누적 수익률은 첫 보유 기간을
      포함해 계산한다(예전엔 월말 리샘플링 때문에 첫 기간이 빠졌다)."""
    names = [k for k, v in (ohlcv or {}).items()
             if v is not None and not v.empty and "Close" in v.columns]
    if len(names) < 3:
        return None
    closes = {}
    for k in names:
        s = pd.Series(ohlcv[k]["Close"]).dropna().astype(float)
        if len(s) >= 65:
            closes[k] = s
    if len(closes) < 3:
        return None
    prices = pd.DataFrame(closes).sort_index()
    end = prices.index[-1]
    start = end - pd.Timedelta(days=int(years * 365))
    prices = prices.loc[prices.index >= start]
    if len(prices) < 252:
        return None
    # 리밸런싱 날짜 쌍 (선정일, 다음 선정일). 마지막 구간은 보유 기간이
    # 없어 제외한다. 2주 간격은 거래일 10일 그리드라 달력 주와 정확히
    # 같지는 않지만 horizon(2주~1달) 검증에는 이 간격이 맞다.
    if rebalance == "biweekly":
        _pos = list(range(0, len(prices) - 10, 10))
        rebalance_pairs = [(prices.index[i], prices.index[i + 10])
                           for i in _pos]
        rebalance_label = "2주 간격(10거래일) 리밸런싱"
        period_label = "2주"
    else:
        try:
            month_ends = prices.resample("ME").last().index
        except ValueError:  # 구버전 pandas는 "ME"를 모른다
            month_ends = prices.resample("M").last().index
        rebalance_pairs = [(month_ends[i], month_ends[i + 1])
                           for i in range(len(month_ends) - 1)]
        rebalance_label = "월말 리밸런싱"
        period_label = "월"
    if len(rebalance_pairs) < 6:
        return None
    # 달력 불일치 수정: outer join 원본에 pct_change를 하면 상대
    # 시장만 거래한 날 다음 거래일에 수익률이 NaN이 돼 실제 움직임이
    # 빠진다. 종목별 ffill(휴장일 수익률 0) 후 pct_change 한다.
    # 첫 관측 전은 NaN이라 상장 전 가짜 가격이 생기지 않는다.
    rets = prices.ffill().pct_change(fill_method=None)
    bench_s = None
    if benchmark is not None:
        _b = pd.Series(benchmark).dropna().astype(float).sort_index()
        bench_s = _b if len(_b) >= 60 else None

    def _bench_ret(d0, d1):
        """벤치마크 기간수익률: d0 이전 마지막 값 -> d1 이전 마지막 값."""
        if bench_s is None:
            return np.nan
        p0 = bench_s.index.searchsorted(d0, side="right")
        p1 = bench_s.index.searchsorted(d1, side="right")
        if p0 == 0 or p1 == 0:
            return np.nan
        v0, v1 = float(bench_s.iloc[p0 - 1]), float(bench_s.iloc[p1 - 1])
        return v1 / v0 - 1 if v0 else np.nan

    equity_parts, holdings_last, cur = [], [], 100.0
    detail_rows, monthly_rows = [], []
    bench_cum, first_rdate = 100.0, None
    eligible_first = eligible_last = None
    # 정렬된 프레임과 위치 인덱스를 미리 준비해 월말마다 boolean 마스크
    # (.loc[index <= 날짜])를 반복하지 않는다. 매크로 윈도우도 종목마다
    # 다시 만들지 않고 월말에 한 번만 만든다(예전엔 종목 루프 안에 있었다).
    frames = {k: ohlcv[k].sort_index() for k in names}
    # 선정 가능(종가 65거래일 이상) 판정용: 종목별 종가 관측일 인덱스
    close_idx = {k: frames[k]["Close"].dropna().index for k in names}
    macro_frames = {lab: pd.Series(s).sort_index()
                    for lab, s in (macro or {}).items()}
    for i, (rdate, nxt) in enumerate(rebalance_pairs):
        window_end = rdate
        mw = {}
        if bucket == "매크로":
            for lab, s in macro_frames.items():
                pos = s.index.searchsorted(window_end, side="right")
                mw[lab] = s.iloc[max(0, pos - 252):pos]
        rs = None
        if regime_scores is not None and not regime_scores.empty:
            pos = regime_scores.index.searchsorted(window_end, side="right")
            rs = float(regime_scores.iloc[pos - 1]) if pos > 0 else None
        # 선정 가능 종목: 리밸런싱일까지 종가 관측이 65거래일 이상인 종목만.
        # 10년 구간에서는 현재 대형주 중에도 당시 상장 전이거나 상장 직후인
        # 종목이 많다. 예전처럼 0점으로 두고 상위 5개에 끼워 넣으면
        # 데이터 없는 종목이 유니버스 순서로 선정될 수 있어 아예 제외한다.
        eligible = [k for k in names
                    if close_idx[k].searchsorted(window_end, side="right") >= 65]
        pit_label = None
        if universe_snapshots:
            _pool, pit_label = pit_pool_at(universe_snapshots, window_end)
            eligible = [k for k in eligible if k in _pool]
        if eligible_first is None:
            eligible_first = len(eligible)
        eligible_last = len(eligible)
        if not eligible:
            continue
        if bucket == "매크로":
            # 200종목×리밸런싱 회귀를 행렬 연산으로 한 번에 (산식 동일)
            scores = _macro_scores_matrix(
                frames, eligible, window_end, mw,
                {"미국 10년물 금리": "diff"})
        else:
            scores = {}
            for k in eligible:
                f = frames[k]
                pos = f.index.searchsorted(window_end, side="right")
                # 오늘 점수 윈도우(최근 120일)와 같은 구간으로 계산한다.
                # 예전 252일 윈도우는 오늘 점수와 구간이 달라 같은 규칙이
                # 아니었고, 2주 간격에서는 계산량도 컸다.
                w = f.iloc[max(0, pos - 120):pos]
                bw = None
                if bench_by_name and k in bench_by_name:
                    bs = bench_by_name[k]
                    bpos = bs.index.searchsorted(window_end, side="right")
                    bw = bs.iloc[max(0, bpos - 120):bpos]
                sc, _, _ = _bucket_score_window(bucket, w, mw, rs, bw)
                scores[k] = sc
        top = sorted(eligible, key=lambda k: scores.get(k, 0.0),
                     reverse=True)[:n]
        holdings_last = top
        seg = rets.loc[(rets.index > window_end) & (rets.index <= nxt), top]
        if seg.empty:
            continue
        # 동일비중 고정: 한쪽 시장만 거래하는 날 그쪽 종목만으로
        # 100% 비중이 되는 재정규화를 하지 않는다. 결측(휴장·폐지 후)
        # 수익률은 0으로 처리한다.
        w = pd.DataFrame(1.0 / len(top), index=seg.index, columns=top)
        port_ret = (seg.fillna(0) * w).sum(axis=1)
        seg_equity = cur * (1 + port_ret).cumprod()
        cur_before, cur = cur, float(seg_equity.iloc[-1])
        equity_parts.append(seg_equity)
        if first_rdate is None:
            first_rdate = window_end
        port_period_ret = cur / cur_before - 1
        bench_period_ret = _bench_ret(window_end, nxt)
        if not np.isnan(bench_period_ret):
            bench_cum *= (1 + bench_period_ret)
        # 기여도: 일별 전일 누적비율 × 비중 × 종목 수익률의 합.
        # 종목별 기여도를 더하면 포트폴리오 기간수익률과 정확히 같다.
        prev_ratio = (seg_equity / cur_before).shift(1).fillna(1.0)
        contrib = (seg.fillna(0) * w).mul(prev_ratio, axis=0).sum()
        for rank, k in enumerate(top, start=1):
            stock_ret = float((1 + seg[k].fillna(0)).prod() - 1)
            detail_rows.append({
                "리밸런싱일": str(window_end.date()),
                "보유 종료일": str(seg.index[-1].date()),
                "순위": rank, "종목": k,
                "버킷 점수": round(float(scores[k]), 1),
                "비중(%)": round(100.0 / len(top), 1),
                "종목 기간수익률(%)": round(stock_ret * 100, 2)
                if not np.isnan(stock_ret) else np.nan,
                "기여도(%p)": round(float(contrib[k]) * 100, 2),
                "포트폴리오 기간수익률(%)": round(port_period_ret * 100, 2),
                "벤치마크 기간수익률(%)": round(bench_period_ret * 100, 2)
                if not np.isnan(bench_period_ret) else np.nan,
                "리밸런싱 시점 레짐": round(rs, 1) if rs is not None else np.nan,
                "모집단": pit_label or "현재 유니버스",
                "선정 가능 종목수": len(eligible),
            })
        monthly_rows.append({
            "리밸런싱일": str(window_end.date()),
            "보유 시작일": str(seg.index[0].date()),
            "보유 종료일": str(seg.index[-1].date()),
            "보유 종목": ", ".join(top),
            "버킷 수익률(%)": round(port_period_ret * 100, 2),
            "벤치마크 수익률(%)": round(bench_period_ret * 100, 2)
            if not np.isnan(bench_period_ret) else np.nan,
            "초과 수익률(%p)": round((port_period_ret - bench_period_ret) * 100, 2)
            if not np.isnan(bench_period_ret) else np.nan,
            "누적 버킷(시작=100)": round(cur, 2),
            "누적 벤치마크(시작=100)": round(bench_cum, 2)
            if bench_s is not None else np.nan,
            "승패": "승" if port_period_ret > 0 else "패",
            "모집단": pit_label or "현재 유니버스",
            "선정 가능 종목수": len(eligible),
        })
    equity = pd.concat(equity_parts) if equity_parts else pd.Series(dtype=float)
    if equity.empty or len(equity) < 60:
        return None
    equity = equity.rename("버킷")
    stats = perf_stats(equity, 252)
    # 누적 수익률은 시작값 100 기준. perf_stats는 첫날 수익률이 반영된
    # 첫 값을 기준으로 잡아 첫날분이 빠지므로 여기서 바로잡는다.
    total = float(equity.iloc[-1]) / 100.0 - 1
    years_span = max(len(equity) / 252, 1 / 252)
    stats["total_return"] = total
    stats["cagr"] = (1 + total) ** (1 / years_span) - 1 if total > -1 else np.nan
    # 승률은 보유 기간(리밸런싱->다음 리밸런싱) 단위, 첫 기간 포함.
    period_rets = [r["버킷 수익률(%)"] for r in monthly_rows]
    wins = sum(1 for r in period_rets if r > 0)
    stats["월간 승률(%)"] = wins / len(period_rets) * 100 if period_rets else np.nan
    stats["월 수"] = len(period_rets)
    stats["승리 개월"] = wins
    # 기간 단위 표기(2주/월). 기존 키는 호환용으로 남긴다.
    stats["기간 승률(%)"] = stats["월간 승률(%)"]
    stats["기간 수"] = len(period_rets)
    stats["승리 기간"] = wins
    if bench_s is not None:
        stats["벤치마크 누적 수익률"] = bench_cum / 100.0 - 1
        stats["초과 누적(%p)"] = (total - (bench_cum / 100.0 - 1)) * 100
    bench_eq = None
    if bench_s is not None and first_rdate is not None:
        # 버킷과 같은 기준일(첫 리밸런싱일) 값=100으로 정규화한다.
        p0 = bench_s.index.searchsorted(first_rdate, side="right")
        b = bench_s.loc[(bench_s.index > first_rdate)
                        & (bench_s.index <= equity.index[-1])]
        if p0 > 0 and len(b) >= 60:
            bench_eq = (b / float(bench_s.iloc[p0 - 1]) * 100).rename("벤치마크")
    return {"start": str(prices.index[0].date()), "end": str(end.date()),
            "months": len(monthly_rows), "stats": stats, "equity": equity,
            "benchmark_equity": bench_eq, "holdings_last": holdings_last,
            "detail": pd.DataFrame(detail_rows),
            "monthly_detail": pd.DataFrame(monthly_rows),
            "universe": sorted(closes), "n_holdings": n,
            "rebalance": rebalance, "rebalance_label": rebalance_label,
            "period_label": period_label, "years": years,
            "segments": backtest_segment_stats(
                monthly_rows, end, exact_total=total,
                exact_bench=(bench_cum / 100.0 - 1) if bench_s is not None else None),
            "pit_universe": bool(universe_snapshots),
            "coverage": {"universe_n": len(names),
                         "eligible_first": eligible_first,
                         "eligible_last": eligible_last},
            "first_rebalance": str(first_rdate.date()) if first_rdate is not None else None}

def dividend_yield_pct(info: dict):
    """배당수익률을 % 단위로. 결측이면 NaN.

    trailingAnnualDividendYield는 소수(0.02=2%)로 안정적이라 우선 사용한다.
    dividendYield만 있으면 소수로 보되, 0.5(50%)를 넘으면 이미 % 단위
    (예: 2.5=2.5%)로 들어온 값으로 판단한다 — Yahoo 응답 단위가 바뀐 적이 있다.
    """
    if not info:
        return np.nan
    v = info.get("trailingAnnualDividendYield")
    if isinstance(v, (int, float)) and not np.isnan(v):
        return float(v) * 100
    v = info.get("dividendYield")
    if isinstance(v, (int, float)) and not np.isnan(v):
        return float(v) if abs(v) > 0.5 else float(v) * 100
    return np.nan

def _cross_check_fwd_per(ttm_per, fwd_per):
    """Fwd PER과 TTM PER 교차 검증. 둘 다 있으면 Fwd가 TTM의 1/3
    미만이면 Yahoo 오값으로 보고 결측으로 둔다(삼성전자 Fwd 2.32 vs
    TTM 25.88 사례). TTM이 없으면 검증 불가라 Fwd를 그대로 둔다."""
    try:
        t = float(ttm_per) if ttm_per is not None else np.nan
        f = float(fwd_per) if fwd_per is not None else np.nan
    except (TypeError, ValueError):
        return fwd_per
    if np.isnan(t) or np.isnan(f):
        return fwd_per
    return np.nan if f < t * 0.35 else fwd_per

def _checked_dividend_yield_pct(info: dict):
    """배당수익률(%) 항목 간 교차 검증. Yahoo 보고값만으로는 삼성전자
    배당 9.85%(실제 약 0.8%) 같은 오값을 걸러낼 수 없다.

    dividendRate(연간 주당 배당, Yahoo 명세상 연간)와 주가
    (regularMarketPrice/previousClose/currentPrice)가 있으면 내재
    수익률(dividendRate/주가)을 계산해 보고값과 비교한다. 2배 넘게
    어긋나면 내재값이 0~15% 범위일 때 내재값을 쓴다. 보고값 자체가
    없으면 내재값으로 복원한다(0~15% 범위일 때만).
    교차 검증이 안 되면 이 탭의 대형주 유니버스 기준 8% 초과는
    결측으로 둔다(빈칸이 틀린 값보다 낫다). 결측이면 NaN.
    """
    reported = dividend_yield_pct(info)
    price = None
    for k in ("regularMarketPrice", "previousClose", "currentPrice"):
        v = info.get(k)
        if isinstance(v, (int, float)) and not np.isnan(v) and v > 0:
            price = float(v)
            break
    dr = info.get("dividendRate")
    implied = np.nan
    if isinstance(dr, (int, float)) and not np.isnan(dr) and dr > 0 and price:
        implied = float(dr) / price * 100
        if not (0 <= implied <= 15):
            implied = np.nan
    if np.isnan(reported):
        return implied
    if not np.isnan(implied) and (reported > implied * 2 or reported < implied / 2):
        return implied
    return reported if reported <= 8.0 else np.nan

def screener_row_from_info(name: str, info: dict):
    """yfinance info dict -> 스크리너 1행. 정보가 부실하면 None.

    비율 지표(ROE 등)는 소수(0.15)를 퍼센트(15)로 바꾼다.
    값이 정확히 0인 경우도 유효한 값으로 유지한다(예전 코드는 0을 결측 처리).
    """
    if not info or len(info) < 5:
        return None
    def _pct_field(key):
        v = info.get(key)
        return float(v) * 100 if isinstance(v, (int, float)) and not np.isnan(v) else np.nan
    return {
        "종목명": name,
        "forwardPE": info.get("forwardPE", np.nan),
        "priceToBook": info.get("priceToBook", np.nan),
        "priceToSalesTrailing12Months": info.get("priceToSalesTrailing12Months", np.nan),
        "enterpriseToEbitda": info.get("enterpriseToEbitda", np.nan),
        "returnOnEquity": _pct_field("returnOnEquity"),
        "revenueGrowth": _pct_field("revenueGrowth"),
        "earningsQuarterlyGrowth": _pct_field("earningsQuarterlyGrowth"),
        "dividendYield": (lambda v: 0.0 if np.isnan(v) else v)(dividend_yield_pct(info)),
        "marketCap": info.get("marketCap", np.nan),
        "데이터 출처": "Yahoo Finance",
    }

# 밸류에이션 배수: 0 이하(적자·자본잠식 등)는 '싸다'가 아니라 비교 불가로 본다
_NONPOSITIVE_AS_MISSING = {"forwardPE", "priceToBook",
                           "priceToSalesTrailing12Months", "enterpriseToEbitda"}

def rank_screener(df: pd.DataFrame, factor_labels, factor_config: dict) -> tuple:
    """팩터별 등수를 합산한 종합 랭킹. 반환: (랭킹 DataFrame, 등수 컬럼 목록).

    결측·비교 불가 값은 해당 팩터 최하위 등수를 받는다(999 같은 임의값으로
    채우지 않음). 종합점수(100)는 합산 점수를 0~100으로 환산한 값이다.
    """
    df_rank = df.copy()
    rank_columns = []
    for f in factor_labels:
        fn = factor_config[f]["field"]; is_asc = factor_config[f]["ascending"]
        col_n = f"{f.split(' ')[0]} 등수"
        series = pd.to_numeric(df_rank[fn], errors="coerce")
        if fn in _NONPOSITIVE_AS_MISSING:
            series = series.where(series > 0)
        df_rank[col_n] = series.rank(ascending=is_asc, method="min", na_option="bottom")
        rank_columns.append(col_n)
    df_rank["합산 점수"] = df_rank[rank_columns].sum(axis=1)
    df_rank["종합 순위"] = df_rank["합산 점수"].rank(ascending=True, method="min").astype(int)
    max_score = df_rank["합산 점수"].max(); min_score = df_rank["합산 점수"].min()
    df_rank["종합점수(100)"] = 100 * (max_score - df_rank["합산 점수"]) / max(max_score - min_score, 1e-9)
    return df_rank, rank_columns

def valuation_row_from_info(name: str, info: dict, is_target: bool = False,
                            fx_per_usd: float = np.nan):
    """yfinance info dict -> 밸류에이션 표 1행. 정보가 부실하면 None.

    비율 지표는 소수(0.15)를 퍼센트(15)로 바꾼다. 값이 정확히 0인 경우도
    유효한 값으로 유지한다(예전 코드는 0인 ROE·이익률을 결측 처리했다).
    배당수익률 결측은 0이 아니라 NaN으로 둔다(무배당과 조회 실패 구분).
    Yahoo 시총(marketCap)은 종목 통화 단위이므로, USD가 아니면
    fx_per_usd(종목 통화 1달러당 단위, 예: KRW 1470·TWD 31·EUR 0.85)로
    나눠 달러로 환산한다. PBR 50배 초과·PER 500배 초과는 Yahoo 오값일
    가능성이 커 결측으로 둔다(실제 PBR이 50배를 넘는 경우는 드물다).
    하한도 둔다: PER 0.5배 미만·PBR 0.1배 미만·PSR 0.02배 미만은
    Yahoo 오값(예: 삼성전자 trailingPE 0.02)일 가능성이 커 결측으로
    둬야 재무제표 보완이 채울 수 있다.
    항목 간 교차 검증도 한다: Fwd PER이 TTM PER의 1/3 미만이면 오값
    (삼성전자 Fwd 2.32 vs TTM 25.88), 매출성장률이 100%를 넘으면
    대형주 기준 비현실적이라 결측으로 둔다. 배당수익률은
    _checked_dividend_yield_pct로 dividendRate/주가와 대조한다.
    """
    if not info or len(info) < 5:
        return None
    def _num(key):
        v = info.get(key)
        return float(v) if isinstance(v, (int, float)) and not np.isnan(v) else np.nan
    def _pct_field(key):
        v = _num(key)
        return v * 100 if not np.isnan(v) else np.nan
    mcap = _num("marketCap")
    if info.get("currency") not in (None, "USD") \
            and isinstance(fx_per_usd, float) and not np.isnan(fx_per_usd) \
            and fx_per_usd > 0:
        mcap = mcap / fx_per_usd
    def _sane(v, lo, cap):
        if np.isnan(v):
            return v
        return v if lo <= v <= cap else np.nan
    ttm_per = _sane(_num("trailingPE"), 0.5, 500)
    fwd_per = _cross_check_fwd_per(ttm_per, _sane(_num("forwardPE"), 0.5, 500))
    rev_growth = _pct_field("revenueGrowth")
    if not np.isnan(rev_growth) and rev_growth > 100:
        rev_growth = np.nan  # 대형주 매출성장률 100% 초과는 비현실적
    return {
        "종목명": name,
        "PER(TTM)": ttm_per,
        "Fwd PER": fwd_per,
        "PBR": _sane(_num("priceToBook"), 0.1, 50),
        "PSR": _sane(_num("priceToSalesTrailing12Months"), 0.02, 200),
        "ROE(%)": _pct_field("returnOnEquity"),
        "영업이익률(%)": _pct_field("operatingMargins"),
        "매출성장률(%)": rev_growth,
        "배당수익률(%)": _checked_dividend_yield_pct(info),
        "시총(10억$)": mcap / 1e9 if not np.isnan(mcap) else np.nan,
        "대상여부": "대상" if is_target else "피어",
        "데이터 출처": "Yahoo info",
    }

def valuation_row_from_statements(name: str, market_cap, net_income, equity,
                                  operating_income, revenue, is_target: bool = False,
                                  fx_per_usd: float = np.nan):
    """재무제표 수치 -> 밸류에이션 1행 (info 조회가 비었을 때의 실데이터 폴백).

    PER=시총/순이익, PBR=시총/자기자본, ROE=순이익/자기자본,
    영업이익률=영업이익/매출. 분모가 0·결측이면 해당 지표만 NaN.
    전부 계산 불가하면 None.
    시총은 달러 단위로 들어온다고 가정한다. 재무제표 수치가 달러가 아닌
    종목 통화(KRW·TWD·EUR 등)인 경우 fx_per_usd(종목 통화 1달러당 단위)로
    나눠 달러로 통일해야 한다 — 나누지 않으면 시총(달러)/순이익(현지 통화)
    처럼 단위가 섞여 PER·PBR이 환율만큼 작아진다(TSM PBR 0.31 사례:
    TWD 자기자본을 달러로 오인). 호출 측은 종목 통화의 fx를 넘긴다.
    계산된 배수에도 상·하한 sanity를 둔다: 시총 단위가 어긋나면
    PER·PBR이 환율 배수만큼 튀므로, 범위 밖 값은 쓰레기값으로 보고
    NaN으로 둔다(실제처럼 표시하지 않음).
    """
    def _f(v):
        return float(v) if isinstance(v, (int, float)) and not np.isnan(v) else np.nan
    mc, ni, eq = _f(market_cap), _f(net_income), _f(equity)
    oi, rev = _f(operating_income), _f(revenue)
    if isinstance(fx_per_usd, float) and not np.isnan(fx_per_usd) \
            and fx_per_usd > 0:
        ni, eq, oi, rev = ni / fx_per_usd, eq / fx_per_usd, \
            oi / fx_per_usd, rev / fx_per_usd
    def _ratio(a, b):
        return a / b if not (np.isnan(a) or np.isnan(b) or b == 0) else np.nan
    def _sane_ratio(v, lo, cap):
        return v if (np.isnan(v) or lo <= v <= cap) else np.nan
    row = {
        "종목명": name,
        "PER(TTM)": _sane_ratio(_ratio(mc, ni), 0.5, 500),
        "Fwd PER": np.nan,  # 재무제표로는 추정 불가 — 비워 둔다
        "PBR": _sane_ratio(_ratio(mc, eq), 0.1, 50),
        "PSR": _sane_ratio(_ratio(mc, rev), 0.02, 200),
        "ROE(%)": _ratio(ni, eq) * 100 if not np.isnan(_ratio(ni, eq)) else np.nan,
        "영업이익률(%)": _ratio(oi, rev) * 100 if not np.isnan(_ratio(oi, rev)) else np.nan,
        "매출성장률(%)": np.nan,
        "배당수익률(%)": np.nan,
        "시총(10억$)": mc / 1e9 if not np.isnan(mc) else np.nan,
        "대상여부": "대상" if is_target else "피어",
        "데이터 출처": "재무제표 계산(Yahoo)",
    }
    core = [row["PER(TTM)"], row["PBR"], row["ROE(%)"]]
    return row if any(not np.isnan(v) for v in core) else None

def summarize_valuation(vdf: pd.DataFrame, target: str) -> dict:
    """대상 종목 vs 피어 중앙값 비교. 비교 불가 항목은 빼고 반환."""
    out = {}
    if vdf is None or vdf.empty or "종목명" not in vdf.columns:
        return out
    tgt = vdf[vdf["종목명"] == target]
    peers = vdf[vdf["종목명"] != target]
    if tgt.empty or peers.empty:
        return out
    for col in ["Fwd PER", "PER(TTM)", "PBR", "ROE(%)"]:
        if col not in vdf.columns:
            continue
        t = pd.to_numeric(tgt[col], errors="coerce").iloc[0]
        med = pd.to_numeric(peers[col], errors="coerce")
        if col.endswith("PER") or col == "PBR":
            med = med.where(med > 0)  # 음수 배수는 '싸다'가 아님
            if not (t > 0):
                continue
        med = med.median()
        if pd.notna(t) and pd.notna(med):
            out[col] = (float(t), float(med))
    return out

def _statement_value(df, labels):
    """재무제표 DataFrame에서 라벨 행의 최근(첫) 열 값. 없으면 NaN."""
    try:
        if df is None or df.empty:
            return np.nan
        for lab in labels:
            if lab in df.index:
                vals = pd.to_numeric(df.loc[lab], errors="coerce").dropna()
                if not vals.empty:
                    return float(vals.iloc[0])
    except Exception:
        pass
    return np.nan

def valuation_display_frame(vdf: pd.DataFrame) -> pd.DataFrame:
    """밸류에이션 표 표시용 프레임(문자열). 숫자 열에 None·문자열이 섞여
    들어와도 숫자로 강제 변환한 뒤 소수 2자리 문자열로 바꾸고, 결측은
    "—"로 표시한다. Styler na_rep는 Streamlit st.dataframe이 무시해
    결측이 문자열 "None"으로 보이던 문제(2026-12-12 라이브 검증)를
    피하려고 표시 단계에서 직접 문자열화한다. 원본 vdf는 NaN 유지라
    CSV·산점도·중앙값 계산에 영향이 없다."""
    disp = vdf.set_index("종목명").drop(columns=["대상여부"], errors="ignore").copy()
    for col in disp.columns:
        if col == "데이터 출처":
            continue
        num = pd.to_numeric(disp[col], errors="coerce")
        disp[col] = ["—" if pd.isna(v) else f"{v:,.2f}" for v in num]
    return disp

def valuation_cell_colors(vdf: pd.DataFrame) -> pd.DataFrame:
    """ROE·영업이익률 열의 배경색(연녹→진녹). 표시 프레임이 문자열이라
    background_gradient를 못 쓰므로, 원본 숫자값으로 색을 직접 계산해
    Styler.apply에 넘긴다. 결측·그 외 열은 빈 스타일."""
    disp = vdf.set_index("종목명").drop(columns=["대상여부"], errors="ignore")
    colors = pd.DataFrame("", index=disp.index, columns=disp.columns)
    for col in ["ROE(%)", "영업이익률(%)"]:
        if col not in disp.columns:
            continue
        num = pd.to_numeric(disp[col], errors="coerce")
        lo, hi = num.min(), num.max()
        for idx, v in num.items():
            if pd.isna(v) or pd.isna(lo) or pd.isna(hi) or hi == lo:
                continue
            t = (v - lo) / (hi - lo)  # 0..1
            # 흰색(255,255,255) -> 연녹 진하게(46,139,87) 보간, 글자는 검정 유지
            r, g, b = (int(255 + (46 - 255) * t * 0.55),
                       int(255 + (139 - 255) * t * 0.55),
                       int(255 + (87 - 255) * t * 0.55))
            colors.loc[idx, col] = f"background-color: rgb({r},{g},{b})"
    return colors

# 탭4 자산군 프리셋: 이름 -> {자산: 목표비중(%)}. 과거 백테스트용 출발점일
# 뿐이며 추천 배분이 아니다(화면에 명시).
PORTFOLIO_PRESETS = {
    "직접 입력": {},
    "미국 성장 (QQQ 중심)": {"QQQ": 50, "SPY": 30, "GLD": 10, "TLT": 10},
    "60/40 (주식·채권)": {"SPY": 60, "BND": 40},
    "올웨더 (레이 달리오)": {"SPY": 30, "TLT": 40, "IEF": 15, "GLD": 7.5, "DBC": 7.5},
    "한국+미국 분산": {"삼성전자": 20, "SK하이닉스": 10, "SPY": 35, "QQQ": 25, "GLD": 10},
    "배당 중심": {"SCHD": 40, "JEPI": 25, "SPY": 20, "TLT": 15},
}


def _fx_quote(currency):
    """종목 통화 -> Yahoo 환율 티커와 역수 여부. (ticker, invert) 또는 None.

    직접 표시(통화/달러, 예: KRW=X=1470): KRW·TWD·JPY·CNY 등.
    역표시(달러/통화, 예: EURUSD=X=1.17 -> fx=1/1.17≈0.85): EUR·GBP·AUD·NZD.
    USD면 fx=1.0이라 환산이 필요 없고, 목록에 없으면 None(환산 안 함).
    """
    if not currency:
        return None
    ccy = str(currency).upper()
    if ccy == "USD":
        return None
    direct = {"KRW", "TWD", "JPY", "CNY", "HKD", "INR", "BRL", "MXN", "SGD",
              "THB", "IDR", "PHP", "MYR", "VND", "ZAR", "TRY", "PLN", "CZK",
              "SEK", "NOK", "DKK", "HUF", "ILS", "AED", "SAR", "QAR", "KWD",
              "CHF", "CLP", "COP", "PEN", "ARS", "EGP", "PKR", "BDT", "LKR",
              "UAH", "RON", "BGN", "ISK"}
    inverse = {"EUR", "GBP", "AUD", "NZD"}
    if ccy in direct:
        return (f"{ccy}=X", False)
    if ccy in inverse:
        return (f"{ccy}USD=X", True)
    return None

def _fx_from_close(close, invert: bool):
    """환율 종가 시리즈 -> 통화 1달러당 단위. 비었거나 0 이하면 NaN."""
    try:
        s = pd.Series(close).dropna()
        if s.empty:
            return np.nan
        p = float(s.iloc[-1])
        if invert:
            return 1.0 / p if p > 0 else np.nan
        return p if p > 0 else np.nan
    except Exception:
        return np.nan

@st.cache_data(ttl=3600, show_spinner=False)
def _fx_per_usd(currency):
    """종목 통화 1달러당 단위(예: KRW→1470, TWD→31, EUR→0.85). 실패 시 NaN.

    fast_info는 Streamlit Cloud에서 Yahoo 차단을 만나 NaN을 돌려주는 경우가
    있어(삼성전자 시총이 원화 단위 그대로 표시됨) yf.download 종가를 쓴다.
    KRW는 FDR USD/KRW로 한 번 더 폴백한다.
    """
    try:
        q = _fx_quote(currency)
        if q is None:
            return 1.0 if str(currency or "").upper() == "USD" else np.nan
        ticker, invert = q
        try:
            df = yf.download(ticker, period="5d", progress=False, auto_adjust=False)
            if df is not None and not df.empty:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                if "Close" in df.columns:
                    v = _fx_from_close(df["Close"], invert)
                    if not np.isnan(v):
                        return v
        except Exception:
            pass
        if str(currency or "").upper() == "KRW" and fdr is not None:
            try:
                s = fdr.DataReader("USD/KRW",
                                   pd.Timestamp.now() - pd.Timedelta(days=10))
                if s is not None and not s.empty:
                    col = "Close" if "Close" in s.columns else s.columns[0]
                    v = _fx_from_close(s[col], False)
                    if not np.isnan(v):
                        return v
            except Exception:
                pass
        return np.nan
    except Exception:
        return np.nan

def _statement_currency(info: dict):
    """재무제표 통화. ADR처럼 상장 통화(USD)와 재무제표 통화(TWD)가 다를 수
    있어 financialCurrency를 우선 쓰고, 없으면 currency로 폴백한다.
    TSM이 대표 사례: 티커는 NYSE ADR(USD)이지만 재무제표는 TWD라,
    currency 기준으로 환산하면 PBR 0.31 왜곡이 그대로 남는다."""
    if not info:
        return None
    return info.get("financialCurrency") or info.get("currency")

# ---------- 네이버 금융 폴백 (한국 종목) ----------
# Yahoo 조회가 실패하거나 핵심 지표가 결측인 한국 종목은 네이버 금융
# 모바일 API(m.stock.naver.com)로 채운다. 2026-12-12 이 VM(해외)에서
# integration/finance 응답 200 확인 — Streamlit Cloud에서도 같은 JSON
# 경로를 쓴다. 값은 전부 네이버가 준 실제 값이며, 화면 출처 열에
# "네이버 금융"으로 명시한다. 네이버도 실패하면 결측(—)으로 둔다.
_NAVER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36",
    "Referer": "https://m.stock.naver.com/",
}
_VALUATION_NUMERIC_FIELDS = ["PER(TTM)", "Fwd PER", "PBR", "PSR", "ROE(%)",
                             "영업이익률(%)", "매출성장률(%)", "배당수익률(%)",
                             "시총(10억$)"]


def kr_stock_code(name_or_ticker):
    """한국 종목 6자리 코드. 한글명은 KR_CODE_MAP, '005930'·'005930.KS'
    형태도 받는다. 한국 종목이 아니면 None."""
    s = str(name_or_ticker or "").strip()
    if s in KR_CODE_MAP:
        s = KR_CODE_MAP[s]
    m = re.fullmatch(r"(\d{6})(?:\.(?:KS|KQ))?", s, re.IGNORECASE)
    return m.group(1) if m else None


def _naver_num(value):
    """네이버 표시 문자열('5.64배', '3.16%', '31,809원') -> float.
    'N/A'·'-'·빈 값은 NaN."""
    if value is None:
        return np.nan
    s = str(value).strip().replace(",", "")
    if s in ("", "-", "N/A", "n/a"):
        return np.nan
    s = re.sub(r"(배|%|원)$", "", s)
    try:
        return float(s)
    except ValueError:
        return np.nan


def parse_naver_market_value(value):
    """네이버 시총 문자열('1,049조 4,070억', '15조 3,262억', '2,912억')
    -> 원화 float. 파싱 불가하면 NaN."""
    if value is None:
        return np.nan
    s = str(value).replace(",", "").strip()
    total, matched = 0.0, False
    for unit, mult in (("조", 1e12), ("억", 1e8), ("만", 1e4)):
        m = re.search(rf"([\d.]+)\s*{unit}", s)
        if m:
            total += float(m.group(1)) * mult
            matched = True
    return total if matched and total > 0 else np.nan


def _naver_finance_series(finance_payload, title):
    """네이버 연간 재무에서 (실적 연도 키 오름차순, 값 목록). 컨센서스
    (isConsensus=Y) 연도는 제외한다 — 추정치를 실적처럼 쓰지 않기 위함."""
    try:
        info = (finance_payload or {}).get("financeInfo") or {}
        actual_keys = sorted(t["key"] for t in info.get("trTitleList", [])
                               if t.get("isConsensus") != "Y")
        for row in info.get("rowList", []):
            if row.get("title") == title:
                cols = row.get("columns") or {}
                return actual_keys, [_naver_num((cols.get(k) or {}).get("value"))
                                      for k in actual_keys]
    except Exception:
        pass
    return [], []


def valuation_row_from_naver(name, integration, finance=None,
                             is_target=False, fx_per_usd=np.nan):
    """네이버 금융 JSON -> 밸류에이션 표 1행. 핵심 지표가 전부 비면 None.

    integration.totalInfos에서 PER·추정PER(Fwd)·PBR·배당수익률·시총,
    finance(연간)에서 ROE·영업이익률·매출성장률(최근 실적 연도 YoY)·
    PSR(시총/최근 실적 매출, 재무 수치는 억원 단위)을 채운다.
    ROE는 재무 ROE가 없으면 EPS/BPS로 근사한다. 배수 sanity 범위는
    Yahoo 행과 동일하게 적용한다."""
    if not integration:
        return None
    infos = {i.get("code"): i.get("value")
             for i in integration.get("totalInfos", []) if isinstance(i, dict)}

    def _sane(v, lo, cap):
        return v if (np.isnan(v) or lo <= v <= cap) else np.nan

    ttm_per = _sane(_naver_num(infos.get("per")), 0.5, 500)
    fwd_per = _cross_check_fwd_per(
        ttm_per, _sane(_naver_num(infos.get("cnsPer")), 0.5, 500))
    mcap_krw = parse_naver_market_value(infos.get("marketValue"))
    mcap_usd_bn = np.nan
    if not np.isnan(mcap_krw) and isinstance(fx_per_usd, float) \
            and not np.isnan(fx_per_usd) and fx_per_usd > 0:
        mcap_usd_bn = mcap_krw / fx_per_usd / 1e9

    def _latest(title):
        _, vals = _naver_finance_series(finance, title)
        vals = [v for v in vals if not np.isnan(v)]
        return vals[-1] if vals else np.nan

    roe = _latest("ROE")
    if np.isnan(roe):
        eps, bps = _naver_num(infos.get("eps")), _naver_num(infos.get("bps"))
        if not np.isnan(eps) and not np.isnan(bps) and bps != 0:
            roe = eps / bps * 100
    _, rev_vals = _naver_finance_series(finance, "매출액")
    rev_pairs = [v for v in rev_vals if not np.isnan(v)]
    rev_growth = np.nan
    if len(rev_pairs) >= 2 and rev_pairs[-2] > 0:
        rev_growth = (rev_pairs[-1] / rev_pairs[-2] - 1) * 100
        if rev_growth > 100:
            rev_growth = np.nan  # Yahoo 행과 같은 상한 sanity
    psr = np.nan
    if not np.isnan(mcap_krw) and rev_pairs and rev_pairs[-1] > 0:
        psr = _sane(mcap_krw / (rev_pairs[-1] * 1e8), 0.02, 200)
    div = _naver_num(infos.get("dividendYieldRatio"))
    if not np.isnan(div) and not (0 <= div <= 15):
        div = np.nan
    row = {
        "종목명": name,
        "PER(TTM)": ttm_per,
        "Fwd PER": fwd_per,
        "PBR": _sane(_naver_num(infos.get("pbr")), 0.1, 50),
        "PSR": psr,
        "ROE(%)": roe,
        "영업이익률(%)": _latest("영업이익률"),
        "매출성장률(%)": rev_growth,
        "배당수익률(%)": div,
        "시총(10억$)": mcap_usd_bn,
        "시가총액(원)": mcap_krw,
        "대상여부": "대상" if is_target else "피어",
        "데이터 출처": "네이버 금융",
    }
    if all(np.isnan(row[k]) for k in _VALUATION_NUMERIC_FIELDS):
        return None
    return row


def merge_valuation_rows(base, fallback):
    """base(Yahoo 행)의 결측 숫자 필드를 fallback(네이버 행)으로 채운다.
    채운 값이 있으면 출처에 '+네이버 금융'을 붙인다. base가 없으면
    fallback 그대로, fallback이 없으면 base 그대로."""
    if base is None:
        return fallback
    if fallback is None:
        return base
    filled = False
    for k in _VALUATION_NUMERIC_FIELDS:
        bv, fv = base.get(k), fallback.get(k)
        if (bv is None or (isinstance(bv, float) and np.isnan(bv))) \
                and isinstance(fv, float) and not np.isnan(fv):
            base[k] = fv
            filled = True
    if filled and "네이버" not in str(base.get("데이터 출처", "")):
        base["데이터 출처"] = f"{base.get('데이터 출처', '')}+네이버 금융".lstrip("+")
    # 네이버 Fwd가 채워졌으면 TTM과 다시 교차 검증한다
    base["Fwd PER"] = _cross_check_fwd_per(base.get("PER(TTM)"),
                                           base.get("Fwd PER"))
    return base


def _naver_get_json(url):
    if requests is None:
        return None
    try:
        r = requests.get(url, headers=_NAVER_HEADERS, timeout=10)
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


def fetch_naver_fundamental(name, is_target, base_row=None):
    """한국 종목 네이버 금융 조회. integration 먼저, 그래도 ROE·
    영업이익률·매출성장률·PSR이 비면 연간 재무까지 조회한다.
    base_row가 있으면 병합한 행을, 없으면 네이버 행을 반환. 실패 시
    base_row를 그대로 반환한다(결측 유지)."""
    code = kr_stock_code(name)
    if not code:
        return base_row
    integration = _naver_get_json(
        f"https://m.stock.naver.com/api/stock/{code}/integration")
    if integration is None:
        return base_row
    fx = _fx_per_usd("KRW")
    naver_row = valuation_row_from_naver(name, integration, None,
                                         is_target, fx)
    merged = merge_valuation_rows(
        dict(base_row) if base_row is not None else None, naver_row)
    needs_finance = merged is None or any(
        merged.get(k) is None
        or (isinstance(merged.get(k), float) and np.isnan(merged[k]))
        for k in ["ROE(%)", "영업이익률(%)", "매출성장률(%)", "PSR"])
    if needs_finance:
        finance = _naver_get_json(
            f"https://m.stock.naver.com/api/stock/{code}/finance/annual")
        if finance is not None:
            naver_row = valuation_row_from_naver(name, integration, finance,
                                                 is_target, fx)
            # integration만으로 만든 행의 ROE 근사(EPS/BPS)가 재무 ROE를
            # 막지 않도록, 병합을 base_row부터 다시 한다
            merged = merge_valuation_rows(
                dict(base_row) if base_row is not None else None, naver_row)
    return merged


# ---------- 네이버 투자자별 매매동향 (한국 종목 실데이터 수급) ----------
# m.stock.naver.com/api/stock/{code}/trend: 최근 10거래일 외국인·기관·
# 개인 순매수 주식수와 외국인 보유율. 2026-12-13 이 VM(해외)에서
# 삼성전자·SK하이닉스·NAVER 응답 200·실값 확인. 프록시가 아니라
# 네이버가 집계한 실제 투자자별 순매수이며, 화면에 출처를 명시한다.
# 순매수 금액은 주식수 x 그날 종가로 추정한 값이라 "추정"으로 표기한다.
def parse_naver_investor_trend(payload):
    """trend 응답(list, 최신순) -> 날짜 오름차순 DataFrame. 형식이
    다르면 빈 DataFrame."""
    if not isinstance(payload, list) or not payload:
        return pd.DataFrame()
    rows = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        date = pd.to_datetime(str(item.get("bizdate") or ""),
                              format="%Y%m%d", errors="coerce")
        if pd.isna(date):
            continue
        rows.append({
            "날짜": date,
            "외국인순매수(주)": _naver_num(item.get("foreignerPureBuyQuant")),
            "기관순매수(주)": _naver_num(item.get("organPureBuyQuant")),
            "개인순매수(주)": _naver_num(item.get("individualPureBuyQuant")),
            "외국인보유율(%)": _naver_num(item.get("foreignerHoldRatio")),
            "종가(원)": _naver_num(item.get("closePrice")),
        })
    if not rows:
        return pd.DataFrame()
    return (pd.DataFrame(rows).drop_duplicates("날짜")
            .sort_values("날짜").reset_index(drop=True))


def investor_flow_summary(name, payload):
    """종목 1개의 투자자 수급 요약 행. 데이터가 없으면 None.
    금액(억원)은 순매수 주식수 x 그날 종가의 합으로 추정한 값이다."""
    df = parse_naver_investor_trend(payload)
    if df.empty:
        return None
    def _amt(col, days):
        part = df.tail(days)
        vals = part[col] * part["종가(원)"] / 1e8
        return float(vals.sum()) if vals.notna().any() else np.nan
    def _shares(col, days):
        vals = df.tail(days)[col]
        return float(vals.sum()) if vals.notna().any() else np.nan
    # 외국인 연속 순매수/순매도 일수 (최신일부터 같은 부호가 이어지는 구간)
    streak, streak_sign = 0, 0
    for v in reversed(df["외국인순매수(주)"].tolist()):
        if v is None or (isinstance(v, float) and np.isnan(v)) or v == 0:
            break
        sign = 1 if v > 0 else -1
        if streak_sign == 0:
            streak_sign = sign
        if sign != streak_sign:
            break
        streak += 1
    f5 = _amt("외국인순매수(주)", 5)
    o5 = _amt("기관순매수(주)", 5)
    if not np.isnan(f5) and not np.isnan(o5):
        if f5 > 0 and o5 > 0:
            verdict = "외국인·기관 동반 순매수"
        elif f5 < 0 and o5 < 0:
            verdict = "외국인·기관 동반 순매도"
        else:
            verdict = "외국인·기관 엇갈림"
    else:
        verdict = "판정 불가"
    latest = df.iloc[-1]
    return {
        "종목": name,
        "기준일": asof_short(latest["날짜"]),
        "판정(최근5일)": verdict,
        "외국인 5일 추정금액(억원)": f5,
        "기관 5일 추정금액(억원)": o5,
        "개인 5일 추정금액(억원)": _amt("개인순매수(주)", 5),
        "외국인 10일 추정금액(억원)": _amt("외국인순매수(주)", 10),
        "기관 10일 추정금액(억원)": _amt("기관순매수(주)", 10),
        "외국인 최근일 순매수(주)": _shares("외국인순매수(주)", 1),
        "외국인 연속": (f"{streak}일 연속 순매수" if streak_sign > 0
                       else f"{streak}일 연속 순매도" if streak_sign < 0
                       else "—"),
        "외국인보유율(%)": float(latest["외국인보유율(%)"])
        if not pd.isna(latest["외국인보유율(%)"]) else np.nan,
        "종가(원)": float(latest["종가(원)"])
        if not pd.isna(latest["종가(원)"]) else np.nan,
        "조회일수": int(len(df)),
    }


def investor_flow_table(rows):
    """요약 행 목록 -> 외국인 5일 추정금액 내림차순 표."""
    rows = [r for r in (rows or []) if r]
    if not rows:
        return pd.DataFrame()
    return (pd.DataFrame(rows)
            .sort_values("외국인 5일 추정금액(억원)", ascending=False,
                         na_position="last")
            .reset_index(drop=True))


def investor_flow_daily(payload):
    """trend 응답 -> 일자별 투자자 추정금액 표 (날짜 오름차순).

    금액(억원)은 순매수 주식수 x 그날 종가로 추정한 값이다. 주식수나
    종가가 없으면 그날 금액은 NaN으로 두고 0으로 지어내지 않는다.
    외국인+기관 누적은 조회 구간(최근 10거래일) 안에서의 누적이다."""
    df = parse_naver_investor_trend(payload)
    if df.empty:
        return pd.DataFrame()
    out = pd.DataFrame({"날짜": df["날짜"]})
    for label, col in (("외국인", "외국인순매수(주)"),
                       ("기관", "기관순매수(주)"),
                       ("개인", "개인순매수(주)")):
        out[f"{label} 추정금액(억원)"] = df[col] * df["종가(원)"] / 1e8
    out["외국인+기관 추정금액(억원)"] = (
        out["외국인 추정금액(억원)"] + out["기관 추정금액(억원)"])
    out["외국인+기관 누적(억원)"] = (
        out["외국인+기관 추정금액(억원)"].cumsum())
    out["외국인보유율(%)"] = df["외국인보유율(%)"]
    out["종가(원)"] = df["종가(원)"]
    return out


def flow_proxy_real_alignment(proxy_score, summary):
    """가격·거래량 프록시 점수와 외국인·기관 실수급(최근 5일 추정금액
    합)의 방향이 같은지 한 문장으로 대조한다. 어느 한쪽이라도 없거나
    중립(0)이면 일치/엇갈림으로 단정하지 않는다."""
    def _num(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return np.nan
        return v
    score = _num(proxy_score)
    s = summary or {}
    real = _num(s.get("외국인 5일 추정금액(억원)")) + \
        _num(s.get("기관 5일 추정금액(억원)"))
    if np.isnan(score) or np.isnan(real):
        return "프록시와 실수급 중 한쪽이 없어 방향을 비교할 수 없습니다."
    head = (f"프록시 점수 {score:+.0f}(-5~+5), 외국인+기관 최근 5일 "
            f"추정금액 {real:+,.0f}억원")
    if score == 0 or real == 0:
        return head + " — 한쪽이 중립이라 방향 일치로 단정하지 않습니다."
    if (score > 0) == (real > 0):
        return head + " — 프록시와 실수급 방향이 일치합니다."
    return head + " — ⚠️ 프록시와 실수급 방향이 엇갈립니다. 프록시만으로 판단하지 마세요."


def daily_kr_flow_check(picks_kr, flow_table):
    """데일리 한국 추천 종목 × 네이버 투자자 실수급 교차확인 표.

    추천 점수는 가격·거래량 프록시 수급을 쓰므로, 외국인·기관 실제
    순매수와 방향이 같은지 따로 대조한다. 순서는 추천 순위 그대로
    유지하고(수급 순으로 다시 정렬하지 않음), 조회 실패 종목은
    값을 지어내지 않고 '조회 실패'로 표시한다."""
    if picks_kr is None or (hasattr(picks_kr, "empty") and picks_kr.empty):
        return pd.DataFrame()
    by_name = {}
    if flow_table is not None and not flow_table.empty and "종목" in flow_table.columns:
        by_name = {r["종목"]: r for _, r in flow_table.iterrows()}
    rows = []
    for _, pick in picks_kr.iterrows():
        name = pick["종목"]
        flow = by_name.get(name)
        if flow is None:
            rows.append({"종목": name, "데일리 점수": pick.get("데일리 점수", np.nan),
                         "기준일": "—", "판정(최근5일)": "조회 실패",
                         "외국인 5일 추정금액(억원)": np.nan,
                         "기관 5일 추정금액(억원)": np.nan,
                         "외국인 연속": "—", "외국인보유율(%)": np.nan,
                         "교차확인": "실수급 조회 실패 — 프록시 점수만으로 판단하지 마세요"})
            continue
        verdict = flow.get("판정(최근5일)", "판정 불가")
        if verdict == "외국인·기관 동반 순매수":
            check = "실수급도 우호적 — 추천 방향과 일치"
        elif verdict == "외국인·기관 동반 순매도":
            check = "⚠️ 실수급은 동반 순매도 — 추천과 엇갈림, 주의"
        elif verdict == "외국인·기관 엇갈림":
            check = "외국인·기관 방향 혼조 — 한쪽만 보고 판단 금지"
        else:
            check = "판정 불가 — 원본 수치를 직접 확인하세요"
        rows.append({"종목": name, "데일리 점수": pick.get("데일리 점수", np.nan),
                     "기준일": flow.get("기준일", "—"), "판정(최근5일)": verdict,
                     "외국인 5일 추정금액(억원)": flow.get("외국인 5일 추정금액(억원)", np.nan),
                     "기관 5일 추정금액(억원)": flow.get("기관 5일 추정금액(억원)", np.nan),
                     "외국인 연속": flow.get("외국인 연속", "—"),
                     "외국인보유율(%)": flow.get("외국인보유율(%)", np.nan),
                     "교차확인": check})
    return pd.DataFrame(rows)


def fetch_naver_investor_flow(name):
    """한국 종목 1개 투자자별 매매동향 요약. 한국 종목이 아니거나
    조회 실패면 None(값을 지어내지 않는다)."""
    code = kr_stock_code(name)
    if not code:
        return None
    payload = _naver_get_json(
        f"https://m.stock.naver.com/api/stock/{code}/trend")
    return investor_flow_summary(name, payload)


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_naver_investor_detail(name):
    """한국 종목 1개의 (요약 행, 일자별 표). 한 번의 trend 조회로 둘 다
    만든다(탭1 실수급 패널용, 1시간 캐시). 한국 종목이 아니거나 조회
    실패면 (None, 빈 표)."""
    code = kr_stock_code(name)
    if not code:
        return None, pd.DataFrame()
    payload = _naver_get_json(
        f"https://m.stock.naver.com/api/stock/{code}/trend")
    return investor_flow_summary(name, payload), investor_flow_daily(payload)


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_investor_flows(names: tuple):
    """한국 종목들의 투자자 수급 병렬 조회(1시간 캐시).
    반환: (표, 실패 종목 목록)."""
    rows, failed = {}, []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_naver_investor_flow, n): n for n in names}
        for fut in as_completed(futs):
            n = futs[fut]
            try:
                r = fut.result()
            except Exception:
                r = None
            if r is None:
                failed.append(n)
            else:
                rows[n] = r
    return (investor_flow_table([rows[n] for n in names if n in rows]),
            [n for n in names if n in failed])


# ---------- 네이버 ETF 실데이터 (순유입·구성종목·괴리율) ----------
# m.stock.naver.com/api/stock/{code}/etfAnalysis: 순자산총액·NAV·괴리율·
# 누적 순유입(1일~1년)·상위 10개 구성종목 비중. 2026-12-15 이 VM(해외)에서
# 주요 ETF 7개 전부 응답 200 확인 — KRX 구성내역이 클라우드에서 막혀도
# 이 경로는 실데이터를 준다. 단 구성종목은 상위 10개까지만이라 전수
# PDF와 다르며, 화면에 그 한계를 명시한다.
def parse_naver_signed_amount_eok(value):
    """네이버 금액 문자열('159억', '-4,018억', '2조 377억', '40.3억')
    -> 억원 float(부호 유지). 파싱 불가하면 NaN.
    parse_naver_market_value는 부호를 버리므로 순유입에는 쓰면 안 된다."""
    if value is None:
        return np.nan
    s = str(value).replace(",", "").strip()
    if s in ("", "-", "N/A"):
        return np.nan
    sign = -1.0 if s.startswith("-") else 1.0
    total = parse_naver_market_value(s.lstrip("+-"))
    if pd.isna(total):
        return np.nan
    return sign * total / 1e8


def naver_etf_row(payload):
    """etfAnalysis JSON -> ETF 실데이터 표 1행. 핵심값이 없으면 None."""
    if not isinstance(payload, dict) or not payload.get("itemName"):
        return None
    inflow = payload.get("cumulativeNetInflowList") or {}
    deviation = _naver_num(payload.get("deviationRate"))
    if str(payload.get("deviationSign") or "").strip() == "-":
        deviation = -abs(deviation) if pd.notna(deviation) else deviation
    dividend = payload.get("dividend") or {}
    return {
        "ETF": payload.get("itemName"),
        "코드": payload.get("itemCode"),
        "기초지수": payload.get("etfBaseIndex"),
        "순자산총액(억원)": parse_naver_signed_amount_eok(payload.get("totalNav")),
        "시가총액(억원)": parse_naver_signed_amount_eok(payload.get("marketValue")),
        "NAV(원)": _naver_num(payload.get("nav")),
        "괴리율(%)": deviation,
        "총보수(%)": _naver_num(payload.get("totalFee")),
        "추적오차(%)": _naver_num(payload.get("chaseErrorRate")),
        "순유입 1일(억원)": parse_naver_signed_amount_eok(
            inflow.get("cumulativeNetInflow1d")),
        "순유입 1주(억원)": parse_naver_signed_amount_eok(
            inflow.get("cumulativeNetInflow1w")),
        "순유입 1개월(억원)": parse_naver_signed_amount_eok(
            inflow.get("cumulativeNetInflow1m")),
        "순유입 3개월(억원)": parse_naver_signed_amount_eok(
            inflow.get("cumulativeNetInflow3m")),
        "배당수익률TTM(%)": _naver_num(dividend.get("dividendYieldTtm")),
        "기준일": inflow.get("referenceDate")
        or payload.get("returnPerformanceReferenceDate"),
    }


def naver_etf_top_holdings(payloads):
    """etfAnalysis JSON 목록 -> 상위 구성종목 합산 표.

    추정 보유액 = ETF 순자산총액 × 편입비중. 각 ETF 상위 10개까지만
    공개되므로 실제 보유액의 하한에 가깝다(전수 아님). 현금·선물처럼
    종목코드가 없는 항목과 비중이 '-'인 항목은 제외한다."""
    agg = {}
    for payload in payloads or []:
        if not isinstance(payload, dict):
            continue
        nav_eok = parse_naver_signed_amount_eok(payload.get("totalNav"))
        for item in payload.get("etfTop10MajorConstituentAssets") or []:
            code = str(item.get("itemCode") or "").strip()
            weight = _naver_num(item.get("etfWeight"))
            if not code or pd.isna(weight) or weight <= 0:
                continue
            name = item.get("itemName") or code
            entry = agg.setdefault(name, {
                "종목명": name, "코드": code, "보유ETF수": 0,
                "추정 보유액(억원)": 0.0, "최대 편입비중(%)": 0.0})
            entry["보유ETF수"] += 1
            if pd.notna(nav_eok):
                entry["추정 보유액(억원)"] += nav_eok * weight / 100.0
            entry["최대 편입비중(%)"] = max(entry["최대 편입비중(%)"], weight)
    if not agg:
        return pd.DataFrame()
    df = pd.DataFrame(agg.values()).sort_values(
        by="추정 보유액(억원)", ascending=False).reset_index(drop=True)
    df.insert(0, "순위", range(1, len(df) + 1))
    return df


def naver_etf_display_frame(df: pd.DataFrame) -> pd.DataFrame:
    """네이버 ETF 표 표시용 프레임(문자열). 결측 순유입이 st.dataframe에서
    문자열 "None"으로 보이던 문제(2026-12-16 라이브 검증)를 피하려고
    결측은 "—"로, 금액은 천단위 쉼표로 직접 문자열화한다. 원본 df는
    숫자 유지라 CSV·요약 계산에 영향이 없다."""
    disp = df.copy()
    text_cols = {"ETF", "코드", "기초지수", "기준일", "종목명"}
    for col in disp.columns:
        if col in text_cols:
            disp[col] = ["—" if pd.isna(v) else str(v) for v in disp[col]]
            continue
        num = pd.to_numeric(disp[col], errors="coerce")
        if col.endswith("(억원)"):
            disp[col] = ["—" if pd.isna(v) else
                         f"{v:,.1f}".removesuffix(".0") for v in num]
        elif col in ("순위", "보유ETF수"):
            disp[col] = ["—" if pd.isna(v) else f"{v:,.0f}" for v in num]
        else:
            disp[col] = ["—" if pd.isna(v) else f"{v:,.2f}" for v in num]
    return disp


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_naver_etf_analysis(codes: tuple):
    """ETF 코드들의 네이버 실데이터 병렬 조회(1시간 캐시).
    반환: (ETF 표, 구성종목 합산 표, 실패 코드 목록)."""
    payloads, failed = {}, []
    with ThreadPoolExecutor(max_workers=7) as ex:
        futs = {ex.submit(_naver_get_json,
                          f"https://m.stock.naver.com/api/stock/{c}/etfAnalysis"): c
                for c in codes}
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                payload = fut.result()
            except Exception:
                payload = None
            if naver_etf_row(payload) is None:
                failed.append(c)
            else:
                payloads[c] = payload
    ordered = [payloads[c] for c in codes if c in payloads]
    rows = [naver_etf_row(p) for p in ordered]
    return (pd.DataFrame(rows), naver_etf_top_holdings(ordered),
            [c for c in codes if c in failed])


# 스크리너(탭6) 한국 종목 네이버 보완: 밸류에이션 행(네이버) -> 스크리너 행.
# EV/EBITDA·이익성장률은 네이버에서 가져오지 않으므로 결측(NaN)으로 둔다
# (없는 값을 지어내지 않는다). Fwd PER이 없으면 TTM PER로 대신 채우지 않는다
# (라벨이 Fwd이므로 다른 지표를 넣으면 오독을 부른다).
_SCREENER_FROM_VALUATION = {
    "forwardPE": "Fwd PER",
    "priceToBook": "PBR",
    "priceToSalesTrailing12Months": "PSR",
    "returnOnEquity": "ROE(%)",
    "revenueGrowth": "매출성장률(%)",
    "dividendYield": "배당수익률(%)",
}
# 이 하한보다 작은 배수는 Yahoo 오값으로 보고 네이버 값으로 교체한다
# (밸류에이션 탭의 하한 sanity와 같은 기준).
_SCREENER_MULTIPLE_FLOOR = {"forwardPE": 0.5, "priceToBook": 0.1,
                            "priceToSalesTrailing12Months": 0.02}

def screener_row_from_valuation(name: str, valuation_row):
    """네이버 밸류에이션 행 -> 스크리너 1행. 행이 없으면 None."""
    if not valuation_row:
        return None
    row = {"종목명": name, "enterpriseToEbitda": np.nan,
           "earningsQuarterlyGrowth": np.nan, "데이터 출처": "네이버 금융"}
    for field, vkey in _SCREENER_FROM_VALUATION.items():
        v = valuation_row.get(vkey)
        row[field] = float(v) if isinstance(v, (int, float)) else np.nan
    mcap = valuation_row.get("시총(10억$)")
    row["marketCap"] = float(mcap) * 1e9 if isinstance(mcap, (int, float)) else np.nan
    return row

def _screener_value_missing(field, value) -> bool:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return True
    floor = _SCREENER_MULTIPLE_FLOOR.get(field)
    return floor is not None and isinstance(value, (int, float)) and value < floor

def merge_screener_row(base_row, naver_screener_row):
    """Yahoo 스크리너 행의 결측·오값 필드만 네이버 행으로 채운다.
    채운 값이 있으면 출처에 '+네이버 금융'을 붙인다."""
    if naver_screener_row is None:
        return base_row
    if base_row is None:
        return naver_screener_row
    merged = dict(base_row)
    filled = False
    for field in list(_SCREENER_FROM_VALUATION) + ["marketCap"]:
        if (_screener_value_missing(field, merged.get(field))
                and not _screener_value_missing(field, naver_screener_row.get(field))):
            merged[field] = naver_screener_row[field]
            filled = True
    if filled and "네이버" not in str(merged.get("데이터 출처", "")):
        merged["데이터 출처"] = f"{merged.get('데이터 출처', '')}+네이버 금융".lstrip("+")
    return merged

def screener_needs_naver(row) -> bool:
    """한국 종목 스크리너 행이 네이버 보완이 필요한 상태인지."""
    if row is None:
        return True
    return any(_screener_value_missing(f, row.get(f))
               for f in ["forwardPE", "priceToBook", "returnOnEquity"])

def _fetch_one_fundamental(name: str, is_target: bool):
    """종목 1개 펀더멘털. Yahoo info 우선, 핵심 지표가 비면 Yahoo
    재무제표로 보완하고, 한국 종목은 그래도 비는 지표를 네이버 금융
    폴백으로 채운다(출처 열에 명시)."""
    if yf is None:
        return fetch_naver_fundamental(name, is_target)
    tk = yf.Ticker(get_yf_ticker(name))
    row = None
    info = {}
    try:
        info = tk.info or {}
        row = valuation_row_from_info(name, info, is_target,
                                      _fx_per_usd(info.get("currency")))
    except Exception:
        row = None
    core_missing = row is None or any(
        np.isnan(row[k]) for k in ["PER(TTM)", "PBR", "ROE(%)"])
    if core_missing:
        try:
            mcap = np.nan
            # 시총은 info 행 값(valuation_row_from_info에서 이미 달러로 환산됨)을
            # 우선 사용한다. info 행이 없을 때만 fast_info 시총을 쓰는데, 이 값은
            # 상장 통화 단위이므로(삼성전자 1.15e15원 사례) fx로 달러 환산한다.
            # 예전 코드는 fast_info 시총을 이미 달러 단위로 보고 나눈 적도,
            # 안 나눈 적도 있어 PER 0.02 오류와 시총 원화 표시가 번갈아 나왔다.
            mcap_from_fastinfo = False
            if row is not None and not np.isnan(row["시총(10억$)"]):
                mcap = row["시총(10억$)"] * 1e9
            else:
                try:
                    mcap = float(tk.fast_info["market_cap"])
                    mcap_from_fastinfo = True
                except Exception:
                    pass
            fx_mcap = _fx_per_usd(info.get("currency"))
            if mcap_from_fastinfo and info.get("currency") not in (None, "USD") \
                    and isinstance(fx_mcap, float) and not np.isnan(fx_mcap) \
                    and fx_mcap > 0:
                mcap = mcap / fx_mcap
            # 재무제표 환산은 financialCurrency 기준: TSM처럼 ADR(USD 상장)에
            # 재무제표가 TWD인 경우 currency 기준으로는 환산이 안 돼 PBR 0.31이
            # 그대로 남는다. 없으면 currency로 폴백.
            fx_stmt = _fx_per_usd(_statement_currency(info))
            inc, bal = tk.income_stmt, tk.balance_sheet
            stmt = valuation_row_from_statements(
                name, mcap,
                _statement_value(inc, ["Net Income", "Net Income Common Stockholders"]),
                _statement_value(bal, ["Stockholders Equity", "Total Equity Gross Minority Interest",
                                       "Common Stock Equity"]),
                _statement_value(inc, ["Operating Income", "Total Operating Income As Reported"]),
                _statement_value(inc, ["Total Revenue", "Operating Revenue"]),
                is_target,
                fx_per_usd=fx_stmt)
            if stmt is not None:
                if row is None:
                    row = stmt
                filled = False
                for k, v in stmt.items():
                    if k in row and isinstance(row[k], float) and np.isnan(row[k]) \
                            and isinstance(v, float) and not np.isnan(v):
                        row[k] = v; filled = True
                if filled:
                    row["데이터 출처"] = "Yahoo info+재무제표"
                # 재무제표 보완 뒤 다시 교차 검증: info에 TTM PER이 없어
                # Fwd 검증을 못 한 채로 남았을 수 있다. 라이브에서 삼성전자
                # Fwd 2.32가 그대로 나온 사례 — TTM이 재무제표에서 25.88로
                # 채워진 뒤에야 비교가 가능하다.
                row["Fwd PER"] = _cross_check_fwd_per(row.get("PER(TTM)"),
                                                       row.get("Fwd PER"))
        except Exception:
            pass
    # 한국 종목 네이버 금융 폴백: Yahoo 조회가 실패했거나(row None)
    # 지표가 하나라도 결측이면 네이버 값으로 채운다. 전부 차 있으면
    # 추가 조회 없이 그대로 반환한다.
    if kr_stock_code(name) and (row is None or any(
            row.get(k) is None
            or (isinstance(row.get(k), float) and np.isnan(row[k]))
            for k in _VALUATION_NUMERIC_FIELDS)):
        row = fetch_naver_fundamental(name, is_target, row)
    return row

@st.cache_data(ttl=3600, show_spinner=False)
def fetch_fundamentals(names: tuple, target: str):
    """피어 펀더멘털 병렬 조회(1시간 캐시). 반환: (행 목록, 실패 종목 목록)."""
    rows, failed = {}, []
    # yf가 없어도 한국 종목은 네이버 금융 폴백으로 조회할 수 있다
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(_fetch_one_fundamental, n, n == target): n for n in names}
        for fut in as_completed(futs):
            n = futs[fut]
            try:
                r = fut.result()
            except Exception:
                r = None
            if r is None:
                failed.append(n)
            else:
                rows[n] = r
    # 야후 info 조회는 간헐적으로 빈 응답을 준다. 실패 종목만 한 번 더
    # 순차 재시도해 성공률을 올린다(전부 성공하면 추가 시간 없음).
    still_failed = []
    for n in failed:
        try:
            r = _fetch_one_fundamental(n, n == target)
        except Exception:
            r = None
        if r is None:
            still_failed.append(n)
        else:
            rows[n] = r
    return [rows[n] for n in names if n in rows], [n for n in names if n in still_failed]

# 매크로 레짐 팩터 정의: (라벨, MACRO_DICT 키 또는 '구리/금', sign, weight)
REGIME_FACTORS = [
    ("VIX", "VIX (공포지수)", -1, 1.0),
    ("달러인덱스 DXY", "달러 인덱스 (DXY)", -1, 0.8),
    ("미국 10년물 금리", "미국 10년물 국채금리", -1, 0.7),
    ("장단기 금리차 10Y-2Y", "미국 10Y-2Y 장단기 금리차", +1, 0.8),
    ("하이일드 스프레드", "미국 하이일드 스프레드", -1, 1.0),
    ("WTI 원유 선물", "WTI 원유 선물", +1, 0.6),
    ("금 선물", "금 선물 (Gold)", -1, 0.6),
    ("구리선물/금선물 비율", "구리/금", +1, 0.9),
    ("원/달러 환율", "원/달러 환율", -1, 0.8),
    ("필라델피아 반도체 SOX", "필라델피아 반도체 지수", +1, 0.8),
]

# 탭2 프리셋: 주식과 매크로를 연관 지어 한 번에 세팅
MACRO_PRESETS = {
    "직접 설정": ("삼성전자, NVDA",
                  ["미국 10년물 국채금리", "미국 10Y-2Y 장단기 금리차", "원/달러 환율"],
                  "주식과 매크로를 직접 골라 겹쳐 봅니다."),
    "금리 민감주 (성장주 vs 금리)": ("NVDA, AAPL, MSFT",
                  ["미국 10년물 국채금리", "미국 2년물 국채금리", "미국 10Y-2Y 장단기 금리차", "미국 하이일드 스프레드"],
                  "금리가 오르면 밸류에이션 부담이 큰 성장주가 어떻게 반응하는지 봅니다."),
    "반도체 사이클": ("NVDA, 삼성전자, SK하이닉스",
                  ["필라델피아 반도체 지수", "대만 가권 지수 (TSMC 중심)", "달러 인덱스 (DXY)", "원/달러 환율"],
                  "SOX·대만 지수와 국내외 반도체주가 같은 사이클로 움직이는지 봅니다."),
    "환율 수혜 (수출주)": ("삼성전자, 현대차, 기아",
                  ["원/달러 환율", "달러 인덱스 (DXY)"],
                  "원화 약세(환율 상승)가 수출주 실적 기대와 어떻게 연결되는지 봅니다."),
    "환율 피해 · 내수주": ("NAVER, 카카오",
                  ["원/달러 환율", "한국 3년물 국채금리"],
                  "환율 상승이 내수·플랫폼주에 부담으로 작용하는 구간을 봅니다."),
    "원자재 연동 (에너지·소재)": ("XOM, S-Oil, POSCO홀딩스",
                  ["WTI 원유 선물", "브렌트유 선물 (Brent)", "천연가스 선물 (Natural Gas)",
                   "구리 선물 (Copper)", "금 선물 (Gold)", "은 선물 (Silver)"],
                  "유가·가스·구리·귀금속 선물 가격이 에너지·소재주와 얼마나 같이 움직이는지 봅니다."),
    "위기 · 안전자산": ("삼성전자, NVDA",
                  ["VIX (공포지수)", "MOVE 인덱스 (채권 변동성)", "금 선물 (Gold)", "은 선물 (Silver)",
                   "미국 하이일드 스프레드", "달러 인덱스 (DXY)"],
                  "공포지표가 튈 때 주식이 얼마나 빠지는지, 안전자산이 버티는지 봅니다."),
}


# 데일리 브리핑 유니버스: 국내 시총 상위 100 + 해외(미국 상장) 시총
# 상위 100, 총 200종목 (스냅샷 근거는 파일 앞부분 UNIVERSE_SNAPSHOT
# 주석과 universe_basis_caption 참고). 추천은 시장별 상위 5개씩 총
# 10종목, 버킷은 시장별 상위 3개씩이다. 종목이 늘어난 만큼 info는
# 1차 점수 상위 후보에만 조회하고(아래 fetch_daily_briefing), 가격은
# 일괄 다운로드로 받는다.
DAILY_UNIVERSE_US = TOP_US_100
DAILY_UNIVERSE_KR = TOP_KR_100_NAMES
# info(밸류에이션) 조회 대상: 1차 점수(모멘텀+수급+레짐, 밸류 제외)
# 시장별 상위 N개 + 시황 버킷 1차 상위 종목. 200종목 전부 info를
# 받으면 조회 대기와 야후 차단 위험이 커진다.
DAILY_INFO_SHORTLIST_PER_MARKET = 30
# 데일리 지수: (화면 라벨, fetch_data용 이름). FRED 금리는 MACRO_DICT 키를 쓴다.
DAILY_INDEX = [
    ("KOSPI", "^KS11"), ("KOSDAQ", "^KQ11"), ("S&P500", "^GSPC"),
    ("나스닥", "^IXIC"), ("다우", "^DJI"), ("VIX", "VIX (공포지수)"),
    ("달러인덱스", "달러 인덱스 (DXY)"), ("원/달러", "원/달러 환율"),
    ("WTI 현물", "WTI 원유 현물"), ("금 선물", "금 선물 (Gold)"),
    ("미국 10년물", "미국 10년물 국채금리"),
]
# 매크로 버킷 민감도용: 화면 라벨 -> MACRO_DICT 키
DAILY_BUCKET_MACRO = {"미국 10년물 금리": "미국 10년물 국채금리",
                      "달러 인덱스": "달러 인덱스 (DXY)",
                      "VIX": "VIX (공포지수)", "WTI 선물": "WTI 원유 선물",
                      "반도체 SOX": "필라델피아 반도체 지수"}

# 데일리 상단 카드 개편 (2026-12-23 사용자 스크린샷 방향):
# 글로벌 마감 주요 지수는 상승 빨강/하락 파랑 채움 카드, 보조 지표는
# 흰 카드. 전부 실데이터(야후/FRED)이며 조회 실패는 실패 카드로 드러낸다.
# (화면 라벨, fetch 이름, 표시 형식) — 형식: index/rate/usd/krw/num
GLOBAL_CLOSE_PRIMARY = [
    ("다우", "^DJI", "index"), ("나스닥", "^IXIC", "index"),
    ("S&P500", "^GSPC", "index"),
    ("필라델피아 반도체", "필라델피아 반도체 지수", "index"),
]
GLOBAL_CLOSE_SECONDARY = [
    ("KOSPI", "^KS11", "index"), ("KOSDAQ", "^KQ11", "index"),
    ("美 10년물 금리", "미국 10년물 국채금리", "rate"),
    ("VIX", "VIX (공포지수)", "num"),
    ("달러인덱스", "달러 인덱스 (DXY)", "num"),
    ("달러/원", "원/달러 환율", "krw"),
    ("WTI 선물", "WTI 원유 선물", "usd"),
    ("브렌트 선물", "브렌트유 선물 (Brent)", "usd"),
    ("금 선물", "금 선물 (Gold)", "usd"),
]
# 美 섹터·테마 ETF 전일 등락 바 (스크린샷 종목 + XLK/XLB/XRT).
# (티커, 한글 이름) — 등락률은 야후 종가 전일 대비, 기준일 명시.
SECTOR_THEME_ETFS = [
    ("ITA", "항공우주/방위"), ("XLE", "에너지"), ("XLC", "통신"),
    ("CIBR", "사이버보안"), ("ARKX", "우주 개발"), ("LIT", "리튬"),
    ("XLI", "산업재"), ("XLU", "유틸리티"), ("XLF", "금융"),
    ("XLV", "헬스케어"), ("XLK", "기술"), ("VGT", "IT"),
    ("VNQ", "부동산/REITs"), ("DRAM", "반도체(메모리)"),
    ("QQQ", "Nasdaq 100"), ("XLY", "임의 소비재"),
    ("XLP", "필수 소비재"), ("SOXX", "반도체"), ("ITB", "주택 건설"),
    ("BITQ", "가상화폐"), ("XLB", "소재"), ("XRT", "소매"),
]
# 시가총액 상위 카드: 유니버스 스냅샷 순위 앞쪽 N종목의 현재 시총.
MCAP_CARD_N = 12

def card_direction(chg_pct) -> str:
    """등락률 -> up/down/flat/failed (한국식 색상 결정용)."""
    try:
        v = float(chg_pct)
    except (TypeError, ValueError):
        return "failed"
    if np.isnan(v):
        return "failed"
    return "up" if v > 0 else ("down" if v < 0 else "flat")

def daily_card_rows(close_df, spec) -> list:
    """종가표 + 카드 스펙 -> 카드 행 목록(스펙 순서 유지).

    조회 실패·데이터 부족 자산도 빼지 않고 실패 행으로 남긴다 —
    빈칸으로 사라지면 조회가 안 된 건지 원래 없는 건지 구분이 안 된다."""
    rows = []
    for label, fetch_name, fmt in spec:
        row = {"라벨": label, "형식": fmt, "값": np.nan,
               "전일대비(%)": np.nan, "전일대비(절대)": np.nan,
               "기준일": None, "실패": True}
        try:
            if close_df is not None and fetch_name in close_df.columns:
                s = pd.Series(close_df[fetch_name]).dropna()
                if len(s) >= 2:
                    last, prev = float(s.iloc[-1]), float(s.iloc[-2])
                    row.update({"값": last, "전일대비(절대)": last - prev,
                                "전일대비(%)": (last / prev - 1) * 100
                                if prev != 0 else np.nan,
                                "기준일": s.index[-1].strftime("%Y-%m-%d"),
                                "실패": False})
        except Exception:
            pass
        rows.append(row)
    return rows

def sector_etf_bar_rows(close_df, spec=SECTOR_THEME_ETFS) -> list:
    """섹터·테마 ETF 등락 바 행: 등락률 내림차순, 실패는 맨 뒤.

    바 길이는 최대 절대 등락률 대비 비율(%)이라 종목 간 상대 크기만
    보여준다(축 왜곡 없음, 수치는 옆에 그대로 표기)."""
    rows = daily_card_rows(close_df, [(f"{name} {tk}", tk, "etf")
                                      for tk, name in spec])
    for row, (tk, name) in zip(rows, spec):
        row["티커"], row["이름"] = tk, name
    ok = [r for r in rows if not r["실패"]]
    failed = [r for r in rows if r["실패"]]
    ok.sort(key=lambda r: -r["전일대비(%)"])
    max_abs = max((abs(r["전일대비(%)"]) for r in ok), default=0) or 1.0
    for r in ok:
        r["바길이(%)"] = abs(r["전일대비(%)"]) / max_abs * 100
    for r in failed:
        r["바길이(%)"] = 0.0
    return ok + failed

def format_mcap(value, market: str) -> str:
    """시총 표시: 해외 조달러, 국내 조원. 결측이면 조회 실패 문구."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "조회 실패"
    if np.isnan(v) or v <= 0:
        return "조회 실패"
    if market == "미국":
        return f"{v / 1e12:.2f}조$"
    jo = v / 1e12
    return f"{jo:,.0f}조원" if jo >= 100 else f"{jo:,.1f}조원"

def mcap_card_rows(names, info_by, chg_by, market: str) -> list:
    """시가총액 상위 카드 행: 현재 시총 내림차순, 시총 실패는 맨 뒤.

    names는 유니버스 스냅샷 순위 앞쪽 종목, info_by는 야후 info 행
    (marketCap은 종목 통화 단위: 해외 USD, 국내 KRW), chg_by는
    {종목: (전일대비%, 기준일)}."""
    rows = []
    for name in names:
        info = (info_by or {}).get(name) or {}
        mcap = info.get("marketCap")
        try:
            mcap = float(mcap)
        except (TypeError, ValueError):
            mcap = np.nan
        chg, asof = (chg_by or {}).get(name, (np.nan, None))
        rows.append({"종목": name, "시장": market, "시가총액": mcap,
                     "시가총액표시": format_mcap(mcap, market),
                     "전일대비(%)": chg, "기준일": asof,
                     "실패": format_mcap(mcap, market) == "조회 실패"})
    rows.sort(key=lambda r: (r["실패"],
                             -(r["시가총액"] if not np.isnan(r["시가총액"])
                               else 0)))
    return rows

# 연금계좌용 국내상장 ETF 유니버스: (ETF명, 종목코드, 자산군).
# 2026-12-16 네이버 etfAnalysis 실조회로 이름·코드를, 야후 차트 API로
# 가격 히스토리를 전부 검증했다. 해외상장 ETF는 넣지 않고, 레버리지·
# 인버스 ETF는 연금계좌 목적에 맞지 않아 제외한다(화면에 명시).
# 주식 추천(DAILY_UNIVERSE_*)과 섞지 않는 별도 섹션 전용이다.
PENSION_ETF_UNIVERSE = [
    ("KODEX 200", "069500", "한국 주식"),
    ("KODEX 코스닥150", "229200", "한국 주식"),
    ("TIGER 코리아TOP10", "292150", "한국 주식"),
    ("PLUS 고배당주", "161510", "배당·저변동"),
    ("TIGER 배당성장", "211560", "배당·저변동"),
    ("TIGER 은행고배당플러스TOP10", "466940", "배당·저변동"),
    ("TIGER 미국S&P500", "360750", "미국 주식"),
    ("TIGER 미국나스닥100", "133690", "미국 주식"),
    ("TIGER 미국다우존스30", "245340", "미국 주식"),
    ("TIGER 미국배당다우존스", "458730", "미국 주식"),
    ("TIGER 미국테크TOP10 INDXX", "381170", "미국 주식"),
    ("KODEX MSCI선진국", "251350", "글로벌 주식"),
    ("TIGER 유로스탁스50(합성 H)", "195930", "글로벌 주식"),
    ("TIGER 일본니케이225", "241180", "글로벌 주식"),
    ("TIGER 차이나CSI300", "192090", "글로벌 주식"),
    ("KODEX 인도Nifty50", "453810", "글로벌 주식"),
    ("KODEX 반도체", "091160", "섹터·테마"),
    ("PLUS 글로벌HBM반도체", "442580", "섹터·테마"),
    ("KODEX 2차전지산업", "305720", "섹터·테마"),
    ("KODEX 은행", "091170", "섹터·테마"),
    ("KODEX 자동차", "091180", "섹터·테마"),
    ("TIGER 헬스케어", "143860", "섹터·테마"),
    ("PLUS K방산", "449450", "섹터·테마"),
    ("SOL 조선TOP3플러스", "466920", "섹터·테마"),
    ("TIGER 미국필라델피아반도체나스닥", "381180", "섹터·테마"),
    ("KODEX 국고채3년", "114260", "채권"),
    ("KIWOOM 국고채10년", "148070", "채권"),
    ("KODEX 단기채권", "153130", "채권"),
    ("KODEX 종합채권(AA-이상)액티브", "273130", "채권"),
    ("TIGER 미국채10년선물", "305080", "채권"),
    ("ACE 미국30년국채액티브(H)", "453850", "채권"),
    ("KODEX iShares미국하이일드액티브", "468380", "채권"),
    ("KODEX iShares미국인플레이션국채액티브", "468370", "채권"),
    ("ACE KRX금현물", "411060", "금·원자재"),
    ("KODEX 골드선물(H)", "132030", "금·원자재"),
    ("KODEX 은선물(H)", "144600", "금·원자재"),
    ("KODEX WTI원유선물(H)", "261220", "금·원자재"),
    ("TIGER 리츠부동산인프라", "329200", "리츠·인프라"),
    ("KODEX 한국부동산리츠인프라", "476800", "리츠·인프라"),
    ("TIGER 미국MSCI리츠(합성 H)", "182480", "리츠·인프라"),
    ("ACE 미국S&P500미국채혼합50액티브", "438080", "주식·채권 혼합"),
]
# ETF 백테스트 벤치마크: 유니버스가 주식·채권·금 혼합이라 단일 주식지수와
# 비교하면 채권 비중이 높은 버킷이 구조적으로 불리해진다. 연금계좌의
# 주식/채권 혼합 운용을 대표하는 KODEX 200 50% + 종합채권 50%로 잡는다.
# 두 ETF 모두 유니버스에도 들어 있어 벤치마크와 후보가 겹치는 점은
# 화면 캡션에 명시한다.
PENSION_ETF_BENCHMARK_LABEL = "KODEX 200 50% + KODEX 종합채권(AA-이상)액티브 50%"
PENSION_ETF_BENCHMARK_TICKERS = ["069500.KS", "273130.KS"]

def pension_etf_names() -> list:
    return [name for name, _, _ in PENSION_ETF_UNIVERSE]

def pension_etf_meta(name: str) -> dict:
    """ETF명 -> {코드, 자산군, 야후 티커}. 유니버스에 없으면 빈 dict."""
    for etf_name, code, asset in PENSION_ETF_UNIVERSE:
        if etf_name == name:
            return {"코드": code, "자산군": asset, "티커": f"{code}.KS"}
    return {}

def is_leveraged_inverse_name(name: str) -> bool:
    """레버리지·인버스 ETF 이름 판정 (유니버스 제외 검증용)."""
    s = str(name or "")
    return any(k in s for k in ("레버리지", "인버스", "곱버스", "2X", "3X",
                                 "숏선물", "울트라"))

def etf_asset_caution(asset: str) -> str:
    """자산군별 일반 주의 문장. 종목별 전망이 아니라 구조적 특성이다."""
    return {
        "채권": "금리 상승 시 채권 가격 하락 가능(만기 길수록 민감)",
        "금·원자재": "원자재 가격·환율 변동에 직접 노출, 분배금이 없을 수 있음",
        "섹터·테마": "특정 섹터 집중이라 시장 전체보다 변동성이 클 수 있음",
        "리츠·인프라": "금리·부동산 경기에 민감할 수 있음",
        "글로벌 주식": "환율 변동이 수익률에 함께 반영됨(헤지 여부 확인)",
        "미국 주식": "환율 변동이 수익률에 함께 반영됨(헤지 여부 확인)",
        "배당·저변동": "배당·분배금은 확정 이자가 아니며 변동 가능",
        "주식·채권 혼합": "주식·채권 비중과 리밸런싱 규칙을 상품 설명에서 확인",
    }.get(asset, "")

def etf_concentration_note(picks_df) -> str:
    """상위 ETF가 한 자산군에 쏠렸으면 알리는 캡션. 쏠림 없으면 빈 문자열."""
    if picks_df is None or not hasattr(picks_df, "empty") or picks_df.empty \
            or "자산군" not in picks_df.columns:
        return ""
    counts = picks_df["자산군"].value_counts()
    top_asset, top_n = counts.index[0], int(counts.iloc[0])
    if top_n >= 3:
        return (f"⚠️ 상위 {len(picks_df)}개 중 {top_n}개가 '{top_asset}' 자산군에 "
                "쏠려 있습니다. 그대로 담으면 자산군 분산이 약해질 수 있어요.")
    return ""

# 오늘의 추천·버킷 점수가 실제로 쓰는 구간: 최근 120거래일(버킷 윈도우)과
# 최근 120일(추천·수급). 200일이면 휴장일을 감안해도 120거래일이 들어가고
# (200일 = 약 143주중일 - 공휴일), 매크로 민감도도 이 윈도우와 겹치는
# 구간만 쓰므로 결과가 같다. 레짐 점수는 팩터별 최근 252개 관측치의
# z-score만 쓰므로 450일(약 300거래일)이면 730일과 같은 점수가 나온다.
# 기간을 줄인 만큼 콜드 가격 조회에서 받는 행 수가 줄어든다.
# 3년치가 필요한 건 버킷 백테스트뿐인데, 그건 최대 6시간 캐시
# (_cached_bucket_backtest)가 자체 조회한다. 예전처럼 프리페치에서
# 유니버스 200종목+버킷 매크로+벤치마크를 전부 3년치로 받으면, 백테스트
# 캐시가 살아 있는 대부분의 데일리 재조회에서도 쓰지 않는 2년치를
# 매번 다시 받는 셈이라 가격·info 구간(콜드 약 18초)이 길어졌다.
DAILY_PREFETCH_DAYS = 200
DAILY_REGIME_DAYS = 450

def daily_prefetch_plan():
    """데일리 조회 계획: 이름 -> 필요한 최대 기간(일).

    예전에는 지수(30일)·레짐(730일, 지금은 450일)·유니버스(3년)·버킷 매크로(3년)·
    벤치마크(3년)를 단계마다 따로 병렬 조회해, 단계가 끝날 때까지
    다음 단계가 기다렸고 같은 자산(VIX·DXY·10년물 등)을 기간만 바꿔
    두 번씩 받았다. 이름별로 가장 긴 기간 한 번만 받아 각 단계에서
    잘라 쓰면 중복 다운로드가 사라지고 전부 한 번에 병렬 조회된다.
    유니버스·버킷 매크로는 오늘 점수에 필요한 만큼(200일)만 받고,
    3년 백테스트 데이터는 6시간 캐시 함수가 따로 받는다.
    연금 ETF 오늘 가격(41개)도 같은 프리페치에 넣어, 주식 구간이
    끝난 뒤에야 ETF 가격을 받던 직렬 대기를 없앤다."""
    plan = {}
    def _need(name, days):
        if days > plan.get(name, 0):
            plan[name] = days
    for _, name in DAILY_INDEX:
        _need(name, 30)
    # 글로벌 마감 카드·섹터 ETF 바: 전일 대비만 필요해 30일이면 충분하다.
    # 대부분 이미 다른 구간(레짐 450일 등)에 있어 추가 조회는 브렌트·
    # 섹터 ETF 22개뿐이고, 일괄 다운로드 한 청크로 들어간다.
    for _lab, _fetch_name, _fmt in (GLOBAL_CLOSE_PRIMARY
                                    + GLOBAL_CLOSE_SECONDARY):
        _need(_fetch_name, 30)
    for _tk, _nm in SECTOR_THEME_ETFS:
        _need(_tk, 30)
    # 상대강도 전략: 시장 지수(S&P500/KOSPI) 1·3개월 초과수익 계산용
    _need("^GSPC", DAILY_PREFETCH_DAYS)
    _need("^KS11", DAILY_PREFETCH_DAYS)
    for _, macro_key, _, _ in REGIME_FACTORS:
        if macro_key != "구리/금":
            _need(macro_key, DAILY_REGIME_DAYS)
    _need("구리 선물 (Copper)", DAILY_REGIME_DAYS)
    for name in DAILY_UNIVERSE_US + DAILY_UNIVERSE_KR:
        _need(name, DAILY_PREFETCH_DAYS)
    for macro_key in DAILY_BUCKET_MACRO.values():
        _need(macro_key, DAILY_PREFETCH_DAYS)
    for _etf_name in pension_etf_names():
        _need(pension_etf_meta(_etf_name)["티커"], DAILY_PREFETCH_DAYS)
    return plan

def _slice_days(df, days, now=None):
    """긴 기간으로 받아 둔 프레임을 최근 days일치로 자른다."""
    if df is None or (hasattr(df, "empty") and df.empty):
        return df
    base = now if now is not None else pd.Timestamp.now()
    start = (base - pd.Timedelta(days=days)).normalize()
    return df.loc[df.index >= start]

def _close_frame_from(fetched, names, days=None, now=None):
    """미리 받아 둔 {이름: OHLCV}에서 ffill 없는 종가표를 만든다.
    fetch_multi와 달리 ffill을 하지 않는 규칙(거래일 달력이 다른 자산을 ffill하면
    전일 대비가 +0.00%로 나오는 문제 방지)."""
    out = pd.DataFrame()
    for name in dict.fromkeys(names):
        d = fetched.get(name)
        if d is None or d.empty or "Close" not in d.columns:
            continue
        s = d["Close"]
        if days is not None:
            s = _slice_days(s, days, now=now)
        if s.empty:
            continue
        s = s.rename(name)
        out = s.to_frame() if out.empty else out.join(s, how="outer")
    return out.sort_index() if not out.empty else out

def format_section_timings(timings: dict) -> str:
    """데일리 구간별 소요시간 dict -> 캡션 한 줄. 없는 구간은 생략.

    가격 조회는 프리페치 구간, info 조회는 1차 상위 후보만 받는
    별도 구간 소요시간이다. price/info가 있으면 옛 prefetch 합계는
    중복이라 표시하지 않는다."""
    timings = timings or {}
    labels = [("price", "가격 조회"), ("info", "info 조회"),
              ("mcap", "시총 카드 info"),
              ("index_regime", "지수·레짐"), ("picks", "추천 계산"),
              ("bucket_today", "버킷 오늘 점수"),
              ("bucket_backtest", "버킷 백테스트(10년, 데일리 계산 안 함·계산된 결과만 표시)"),
              ("etf", "연금 ETF 버킷·백테스트(info 조회 뒤 제출)")]
    if not any(isinstance(timings.get(k), (int, float))
               for k in ("bucket_today", "bucket_backtest")):
        labels.insert(4, ("buckets", "버킷·백테스트"))
    if not any(isinstance(timings.get(k), (int, float))
               for k in ("price", "info")):
        labels.insert(0, ("prefetch", "가격·info 조회"))
    parts = [f"{lab} {timings[key]:.0f}초" for key, lab in labels
             if isinstance(timings.get(key), (int, float))]
    return " · ".join(parts)

def daily_picks_display_frame(df: pd.DataFrame) -> pd.DataFrame:
    """추천 표 표시용 문자열 프레임. 결측(None/NaN)은 "—"로 바꾼다.

    Streamlit st.dataframe은 숫자 열의 NaN을 "None" 문자열로 보여준
    사례가 있어(MCD ROE 결측, 2026-12-17 라이브), 밸류에이션 표와
    같은 방식으로 표시 단계에서만 문자열화한다. 원본 숫자 프레임은
    그대로라 점수·CSV·챗봇에는 영향이 없다."""
    if df is None or df.empty:
        return df
    digits = {"데일리 점수": 1, "1개월(%)": 1, "3개월(%)": 1, "MFI": 0,
              "CMF": 2, "RVOL": 1, "Fwd PER": 1, "ROE(%)": 0}
    out = df.copy()
    for col, d in digits.items():
        if col not in out.columns:
            continue
        def _fmt(v, d=d):
            try:
                f = float(v)
            except (TypeError, ValueError):
                return "—"
            return "—" if np.isnan(f) else f"{f:.{d}f}"
        out[col] = out[col].map(_fmt)
    return out

def merge_daily_info_row(yahoo_row, naver_row):
    """데일리 추천용 info 행(screener 형식)의 결측을 네이버 밸류에이션
    행으로 채운다. Yahoo가 Fwd PER·ROE를 비워 추천 표가 빈칸이 되던
    한국 종목용. 채운 값이 있으면 출처에 '+네이버 금융'을 붙인다."""
    if naver_row is None:
        return yahoo_row
    row = dict(yahoo_row) if yahoo_row else {
        "종목명": naver_row.get("종목명"), "데이터 출처": ""}
    mapping = [("forwardPE", "Fwd PER"), ("returnOnEquity", "ROE(%)"),
               ("dividendYield", "배당수익률(%)"),
               ("priceToBook", "PBR"),
               ("priceToSalesTrailing12Months", "PSR"),
               ("revenueGrowth", "매출성장률(%)"),
               # 국내 시총 카드 조회 실패 대응: 야후 marketCap이 비면
               # 네이버 시총(원)으로 채운다.
               ("marketCap", "시가총액(원)")]
    filled = False
    for dst, src in mapping:
        cur, val = row.get(dst), naver_row.get(src)
        if (cur is None or (isinstance(cur, float) and np.isnan(cur))) \
                and isinstance(val, (int, float)) and not np.isnan(val):
            row[dst] = float(val)
            filled = True
    if filled and "네이버" not in str(row.get("데이터 출처", "")):
        row["데이터 출처"] = f"{row.get('데이터 출처', '')}+네이버 금융".lstrip("+")
    return row if row.get("데이터 출처") else None

def daily_info_coverage(info_by: dict, names) -> dict:
    """info 조회 커버리지: 성공/Fwd PER/ROE/네이버 보완 종목 수.
    추천 표 빈칸이 조회 실패인지 원래 결측인지 캡션으로 구분하기 위함."""
    rows = [(info_by or {}).get(n) for n in names]
    def _has(row, key):
        v = (row or {}).get(key)
        return isinstance(v, (int, float)) and not np.isnan(v)
    # 성공은 최종 실패(daily_info_retry_names)와 같은 기준(info_row_usable:
    # Fwd PER·ROE 중 하나라도 실수치)으로 센다. 행만 있고 둘 다 빈
    # 종목(시총만 있는 행 등)을 성공으로 세면 성공+실패가 전체를
    # 넘어 화면 수치가 서로 어긋난다(2026-12-28 라이브 성공 60/61·
    # 최종 실패 3종목). 네이버 보완·만료 캐시도 성공 행 안에서만 센다.
    usable = [r for r in rows
              if _has(r, "forwardPE") or _has(r, "returnOnEquity")]
    return {"total": len(names),
            "ok": len(usable),
            "fwd_per": sum(1 for r in rows if _has(r, "forwardPE")),
            "roe": sum(1 for r in rows if _has(r, "returnOnEquity")),
            "naver": sum(1 for r in usable
                         if "네이버" in str(r.get("데이터 출처", ""))),
            "stale": sum(1 for r in usable if r.get("info_stale"))}

def info_row_usable(row) -> bool:
    """info 행이 추천 표에 쓸 만한지: Fwd PER·ROE 중 하나라도 실수치.
    둘 다 비면 조회 실패와 다름없어 캐시·성공으로 세지 않는다."""
    if not row:
        return False
    for key in ("forwardPE", "returnOnEquity"):
        v = row.get(key)
        if isinstance(v, (int, float)) and not np.isnan(v):
            return True
    return False

def daily_info_retry_names(info_by: dict, names) -> list:
    """1차 info 조회에서 쓸 만한 값을 못 받은 종목(재시도 대상)."""
    return [n for n in names if not info_row_usable((info_by or {}).get(n))]

def daily_info_shortlist(prelim_rows, flow_rows=None,
                         per_market=DAILY_INFO_SHORTLIST_PER_MARKET,
                         flow_per_market=10) -> list:
    """info(밸류에이션) 조회 대상 종목 목록.

    유니버스가 200종목이라 전부 info를 받으면 조회 대기와 야후 차단
    위험이 커진다. 1차 점수(모멘텀+수급+레짐, 밸류에이션 제외)
    시장별 상위 per_market개와, 시황 버킷 1차 점수 시장별 상위
    flow_per_market개(배당 가점 반영용)의 합집합만 조회한다.
    1차 순위가 낮아 제외된 종목은 밸류에이션 점수를 받을 기회가
    없다는 한계가 있어 화면 캡션에 명시한다."""
    def _top(rows, n):
        by_market = {}
        for r in sorted(rows or [], key=lambda r: -r.get("점수", 0)):
            lst = by_market.setdefault(r.get("시장"), [])
            if len(lst) < n and r.get("종목") not in lst:
                lst.append(r["종목"])
        return [name for market in ("미국", "한국")
                for name in by_market.get(market, [])]
    out = []
    for name in _top(prelim_rows, per_market) + _top(flow_rows, flow_per_market):
        if name not in out:
            out.append(name)
    return out

# info 캐시는 성공(쓸 만한 Fwd PER/ROE)한 행만 6시간 보관한다.
# st.cache_data는 실패(None)까지 6시간 캐시해, 야후가 잠깐 막힌
# 순간 조회하면 미국 종목 Fwd PER·ROE가 6시간 내내 빈칸으로
# 굳는 문제가 있었다(2026-12-18 라이브 info 30/60, 미국 전멸).
# 실패는 캐시하지 않아 다음 브리핑에서 다시 시도한다.
_DAILY_INFO_CACHE = {}
_DAILY_INFO_CACHE_LOCK = threading.Lock()
DAILY_INFO_CACHE_TTL_SEC = 24 * 3600
# 만료 캐시라도 야후 차단 중에는 마지막 성공 값을 기준일과 함께
# 보여주는 편이 빈칸보다 낫다(최대 7일). 신선한 값으로 위장하지
# 않도록 행에 info_stale 표시를 남긴다.
DAILY_INFO_STALE_MAX_SEC = 7 * 24 * 3600

def _fetch_daily_info(name, need_mcap=False):
    """추천 점수용 밸류에이션 info 1종목(성공 행만 6시간 캐시).
    조회 대상은 1차 상위 후보만이다. need_mcap이면 캐시 행에 시총이
    없을 때 다시 조회한다 — 시총 없이 캐시된 행을 그대로 돌려주면
    시총 카드가 6시간 내내 조회 실패로 굳는다(2026-12-23 국내 4종목)."""
    now = time.time()
    with _DAILY_INFO_CACHE_LOCK:
        hit = _DAILY_INFO_CACHE.get(name)
        if hit and now - hit[0] < DAILY_INFO_CACHE_TTL_SEC:
            _cached = dict(hit[1])
            if not need_mcap or _cached.get("marketCap"):
                return _cached
    row = _fetch_daily_info_once(name)
    if info_row_usable(row) or (row and row.get("marketCap")):
        with _DAILY_INFO_CACHE_LOCK:
            _DAILY_INFO_CACHE[name] = (now, dict(row))
        return row
    # 조회 실패: 만료된 마지막 성공 캐시가 있으면 기준일 표시와 함께
    # 돌려준다(야후 일시 차단 중 빈칸 방지).
    with _DAILY_INFO_CACHE_LOCK:
        hit = _DAILY_INFO_CACHE.get(name)
    if hit and now - hit[0] < DAILY_INFO_STALE_MAX_SEC:
        _stale = dict(hit[1])
        _stale["info_stale"] = True
        _stale["info_cached_at"] = hit[0]
        return _stale
    return row

def naver_worldstock_row(name, finance, basic=None):
    """네이버 해외주식 연간 재무 -> 데일리 info 행(screener 형식).

    야후 info가 해외 종목에서 통째로 막히는 경우(2026-12-23 라이브
    info 29/61, 성공분이 한국 종목 수와 일치)의 폴백이다. 가장
    최근 연도 열의 PER을 Fwd PER 자리에 쓰고(미래 회계연도 열은
    추정 실적 기준), ROE는 같은 열 PBR/PER로 계산한다
    (EPS/BVPS = ROE). 열 기준일을 행에 남겨 출처를 밝힌다."""
    rows = {r.get("title"): r.get("columns") or {}
            for r in (finance or {}).get("rowList") or []}
    per_cols = rows.get("PER") or {}
    dates = sorted(per_cols.keys())
    if not dates:
        # PER 열이 통째로 빈 종목(SPCX·ANT: 적자라 PER 자체가 없음)은
        # 다른 행의 연도 열을 기준일로 쓰고, basic 시총만이라도
        # 돌려준다. 예전엔 여기서 None이라 시총 카드가 조회 실패로
        # 굳었다(2026-12-28 라이브 SPCX·ANT, 네이버 basic에는
        # marketValueFullRaw 2.1조$가 실재).
        dates = sorted({d for cols in rows.values() for d in (cols or {})})
    if not dates:
        return None
    def _val(title, date):
        v = ((rows.get(title) or {}).get(date) or {}).get("value")
        try:
            return float(str(v).replace(",", ""))
        except (TypeError, ValueError):
            return np.nan
    date = dates[-1]
    per_raw, pbr = _val("PER", date), _val("PBR", date)
    per = per_raw if (isinstance(per_raw, float)
                      and 0.5 < per_raw < 500) else np.nan
    # ROE는 PER이 sanity 범위(500배)를 넘어 표시에서 제외돼도 원본
    # PER로 계산한다(PANW 추정 PER 1,042배·PBR 14.85 -> ROE 1.4%).
    # 예전엔 둘 다 비어 최종 실패로 떨어졌다.
    roe = (pbr / per_raw * 100) if (isinstance(pbr, float)
                                    and isinstance(per_raw, float)
                                    and not np.isnan(pbr)
                                    and not np.isnan(per_raw)
                                    and per_raw > 0) else np.nan
    if isinstance(roe, float) and not (-200 < roe < 500):
        roe = np.nan
    mcap = np.nan
    try:
        mcap = float((basic or {}).get("marketValueFullRaw"))
    except (TypeError, ValueError):
        pass
    if np.isnan(per) and np.isnan(roe) and np.isnan(mcap):
        return None
    return {"종목명": name, "forwardPE": per, "priceToBook": pbr,
            "returnOnEquity": roe,
            "dividendYield": _val("배당수익률", date),
            "marketCap": mcap,
            "데이터 출처": f"네이버 해외주식 재무({date} 연도 열)",
            "info_asof": date}

def naver_worldstock_codes(ticker):
    """네이버 해외주식 로이터 코드 후보(우선순위 순).

    2026-12-23 라이브 info 최종 실패 6종목(BRK-B·ANET·ABBV·SONY 등)
    원인: 코드 형식이 종목마다 다르다. NYSE 일부는 티커 그대로(DIS),
    NASDAQ은 '.O'(AAPL.O·SPCX.O·ANT.O), NYSE 일부는 '.K'(ABBV.K·
    ANET.K·SONY.K, 자동완성 API로 확인), 클래스주는 소문자 접미사
    (BRK-B -> BRKb). 틀린 코드는 409를 반환한다."""
    codes = []
    if "-" in ticker:
        base, cls = ticker.rsplit("-", 1)
        if len(cls) == 1 and cls.isalpha():
            codes.append(f"{base}{cls.lower()}")
    codes += [ticker, f"{ticker}.O", f"{ticker}.K"]
    out = []
    for c in codes:
        if c not in out:
            out.append(c)
    return out

def _naver_worldstock_code_via_search(ticker):
    """후보 코드가 전부 실패하면 네이버 자동완성으로 로이터 코드를
    찾는다. 티커가 정확히 일치하는 미국 상장 항목만 쓴다."""
    import urllib.parse
    payload = _naver_get_json(
        "https://ac.stock.naver.com/ac?q="
        + urllib.parse.quote(ticker) + "&target=stock")
    for item in (payload or {}).get("items") or []:
        if item.get("code") == ticker and item.get("nationCode") == "USA":
            return item.get("reutersCode")
    return None

def fetch_naver_worldstock_info(name):
    """해외 종목 네이버 폴백 조회. 로이터 코드 후보를 차례로 시도하고,
    전부 실패하면 자동완성 검색으로 찾은 코드를 마지막으로 시도한다."""
    ticker = get_yf_ticker(name)
    codes = naver_worldstock_codes(ticker)
    for attempt in range(2):
        for code in codes:
            finance = _naver_get_json(
                f"https://api.stock.naver.com/stock/{code}/finance/annual")
            if not finance or not finance.get("rowList"):
                continue
            basic = _naver_get_json(
                f"https://api.stock.naver.com/stock/{code}/basic")
            row = naver_worldstock_row(name, finance, basic)
            if row:
                return row
        # 후보가 전부 실패한 뒤에만 자동완성으로 코드를 찾아 재시도
        # (성공하는 종목에 검색 호출을 더하지 않기 위함).
        if attempt == 0 and ticker:
            searched = _naver_worldstock_code_via_search(ticker)
            if searched and searched not in codes:
                codes = [searched]
                continue
        break
    return None

def _fetch_daily_info_once(name):
    """info 1종목 실조회 1회(Yahoo, 한국 종목은 네이버 결측 보완)."""
    row = None
    try:
        info = yf.Ticker(get_yf_ticker(name)).info or {}
        row = screener_row_from_info(name, info)
    except Exception:
        row = None
    # 한국 종목은 Yahoo info에 Fwd PER·ROE가 비는 경우가 있어
    # (추천 표 빈칸) 네이버 금융으로 결측만 채운다. 시총 환산이
    # 필요 없어 환율 조회 없이 integration(+필요 시 연간 재무)만 본다.
    def _missing(r, key):
        v = (r or {}).get(key)
        return not (isinstance(v, (int, float)) and not np.isnan(v))
    code = kr_stock_code(name)
    if code and (_missing(row, "forwardPE") or _missing(row, "returnOnEquity")
                 or _missing(row, "marketCap")):
        try:
            integration = _naver_get_json(
                f"https://m.stock.naver.com/api/stock/{code}/integration")
            naver_row = valuation_row_from_naver(name, integration, None)
            if _missing(merge_daily_info_row(row, naver_row), "returnOnEquity"):
                finance = _naver_get_json(
                    f"https://m.stock.naver.com/api/stock/{code}/finance/annual")
                if finance is not None:
                    naver_row = valuation_row_from_naver(
                        name, integration, finance)
            row = merge_daily_info_row(row, naver_row)
        except Exception:
            pass  # 네이버도 실패하면 Yahoo 행(결측 포함) 그대로
    if not code and (not info_row_usable(row)
                     or _missing(row, "marketCap")):
        # 해외 종목: 야후 info가 막히거나 시총이 비면(SPCX·ANT 시총
        # 카드 조회 실패) 네이버 해외주식 재무로 결측만 보완.
        try:
            naver_row = fetch_naver_worldstock_info(name)
        except Exception:
            naver_row = None
        if naver_row:
            if row:
                merged = dict(row)
                for k, v in naver_row.items():
                    cur = merged.get(k)
                    if cur is None or (isinstance(cur, float)
                                       and np.isnan(cur)):
                        merged[k] = v
                merged["데이터 출처"] = (
                    f"{row.get('데이터 출처', '')}+네이버 해외주식"
                ).lstrip("+")
                row = merged
            else:
                row = naver_row
    return row

# 백테스트 계산 로직·반환 구조가 바뀌면 이 버전을 올린다. 캐시 키에
# 포함돼 있어, 올리는 즉시 기존 6시간 캐시(데일리 브리핑 1시간 캐시 포함)가
# 무효화되고 새 로직으로 다시 계산한다.
# v2-detail: 리밸런싱·월별 상세 기록 포함 (2026-12-15 상세보기)
# v3-pension-etf: 연금계좌용 국내상장 ETF 버킷·백테스트 추가 (2026-12-16)
# v4-numpy-scores: 버킷 점수 계산을 numpy로 교체해 콜드 조회 단축
#   (산식 동일, 부동소수 경계값까지 새 계산으로 다시 계산하게 버전 상향)
# v5-shared-dataset: 3개 버킷이 백테스트 3년치 데이터셋을 한 번만 받아
#   공유 (값은 동일, 새 조회 경로로 다시 계산하게 버전 상향)
# v6-bulk-download: 야후 다중 티커 일괄 다운로드로 조회 경로 교체
#   (값은 동일해야 하며, 새 경로로 다시 계산하게 버전 상향)
# v7-daily-info-naver: 데일리 info 한국 종목 네이버 폴백 + 가격/info
#   소요시간 분리·커버리지 캡션 (옛 브리핑 캐시의 빈칸 표를 무효화)
# v8-prefetch-slim-fred-cache: 프리페치 기간 축소 + FRED 6시간 캐시
# v10-picks-display-overlap: 추천 표 결측 "—" 표시, 버킷 백테스트
#   조회를 오늘 점수 계산과 병렬로 겹치고 구간 시간 분리 표시
# v21-info-count-mcap-caption: info 성공 카운트를 최종 실패와 같은
#   기준(Fwd PER·ROE 중 하나 실수치)으로 통일(성공+실패=전체),
#   PER 열이 빈 해외 종목(SPCX·ANT)도 네이버 basic 시총만으로 행
#   생성, PER sanity 제외 시에도 ROE는 원본 PER로 계산(PANW),
#   벤치마크 캡션에 휴장일 수익률 0% 명시, info 재시도 쉼 11->7초.
# v19-naver-reuters-codes: 네이버 해외주식 로이터 코드 후보 확장
#   (.K·클래스주 소문자·자동완성 폴백, BRK-B/ABBV/ANET/SONY 실패
#   수정), 시총 결측 시에도 네이버 보완(SPCX·ANT 카드), 출처 캡션·
#   사이드바 표기를 실제 보완 경로와 일치. 백테스트 산식 동일.
# v17-daily-no-backtest-compete: 데일리 조회에서 주식 10년 백테스트를
#   제출하지 않는다(2026-12-23 라이브 콜드 116초·info 29/61 급락 —
#   백테스트 일괄 다운로드가 프리페치·info와 야후 요청을 두고 경쟁).
#   데일리는 이미 계산된 결과(메모)만 표시하고, 계산은 추천종목 탭
#   버튼에서만 실행한다. 연금 ETF 백테스트 제출은 info 조회 뒤로
#   미루고, info 실패 재시도는 2라운드(쉬는 시간 확대)로 강화.
#   백테스트 산식·값은 동일하다.
# v16-strategy-10y: 주식 전략 백테스트 3년 -> 10년(2주 간격 유지),
#   구간별 성과(전체/최근 3년/이전/전반/후반), 상장 65거래일 미만
#   종목 선정 제외, 신규 전략 채택, 데일리는 백테스트 완료를 기다리지
#   않고 요약만(상세는 추천종목 탭 버튼으로 조회). 연금 ETF는 3년 유지.
# v15-strategy-tab: 추천종목 탭 신설 + 전략 5개(상대강도·낙폭과대 반등
#   추가), 주식 백테스트 월말 -> 2주 간격 리밸런싱, 점수 윈도우 252일
#   -> 오늘 점수와 같은 120일, 데일리 추천 간추림, 시총 네이버 보완.
#   백테스트 수치가 이전과 달라지는 것은 이 변경 때문이다.
# v14-daily-cards: 데일리 상단 카드 개편(글로벌 마감·시가총액 상위·
#   美 섹터·테마 ETF 바) + 카드 데이터 포함으로 브리핑 캐시 무효화.
#   백테스트 산식은 동일하다.
# v13-info-retry: info 성공 행만 6시간 캐시(실패 미캐시),
#   info 워커 8->4 + 실패 종목 워커 2개 재시도, 실패/복구 캡션.
#   2026-12-18 라이브 미국 info 전멸(30/60) 대응. 산식 동일.
# v12-yahoo-throttle: 야후 일괄 청크 25->50, 일괄 동시 호출 전역
#   최대 3개(세마포어), 프리페치 워커 16->4·info 워커 16->8.
#   v11에서 병렬을 늘리자 가격 구간이 7초->33초로 포화된 데 대한
#   동시성 축소 실험. 산식·값 동일, 콜드 시간 실측으로 판단한다.
# v11-early-backtest-overlap: 주식·연금 ETF 백테스트를 브리핑 맨 처음에
#   제출해 프리페치·추천 계산과 겹치고, 데이터셋 잠금을 키별로 나눠
#   주식/ETF 데이터셋을 병렬 조회, 연금 ETF 오늘 가격도 프리페치에 포함
# v9-top100-universe: 추천 유니버스 국내·해외 시총 상위 100+100으로
#   교체, info 1차 상위 후보 조회, 매크로 백테스트 금리 diff 변환
#   키 수정(라벨 불일치로 pct로 계산되던 문제) + 행렬 고속화
# v23-featured-rule-cards: 데일리 규칙형 특징주 카드(등락률·RVOL·
#   120거래일 고점 근접, 뉴스 이유 없음) + 브리핑 구조 변경으로 캐시
#   무효화. 백테스트 산식은 동일하다.
BACKTEST_CACHE_VERSION = "v23-featured-rule-cards"
# 주식 전략 백테스트 기간(년). 연금 ETF는 상장 기간이 짧은 ETF가 많아
# 3년을 유지한다(사용자 지시는 추천 전략 백테스트 10년 연장).
STRATEGY_BACKTEST_YEARS = 10
ETF_BACKTEST_YEARS = 3

def backtest_cache_key(bucket_name, day) -> str:
    """버킷 백테스트 캐시 키: 버킷 + 날짜(KST) + 로직 버전. 백테스트는
    월말 리밸런싱 시뮬레이션이라 하루 안에 결과가 거의 안 바뀌므로,
    데일리 브리핑 1시간 캐시가 만료돼도 백테스트(약 12초)는 다시
    계산하지 않는다. 단 계산 로직이 바뀌면 BACKTEST_CACHE_VERSION을
    올려 옛 결과가 최대 6시간 남아 있지 않게 한다."""
    return f"{bucket_name}|{day}|{BACKTEST_CACHE_VERSION}"

def backtest_dataset_names(fetch_names, benchmark_tickers):
    """백테스트 데이터셋에 필요한 이름 합집합(중복 제거, 순서 유지).

    기술적·매크로 버킷은 레짐 팩터가 필요 없고 시황만 필요하지만,
    3개 버킷이 데이터셋 하나를 공유하려면 합집합을 한 번 받는 편이
    버킷마다 유니버스 전체를 다시 받는 것보다 훨씬 싸다."""
    names = (list(fetch_names) + list(DAILY_BUCKET_MACRO.values())
             + list(benchmark_tickers)
             + [mk for _, mk, _, _ in REGIME_FACTORS if mk != "구리/금"]
             + ["구리 선물 (Copper)"])
    return list(dict.fromkeys(names))

# 버킷 백테스트 3개는 병렬로 도는데, 각자 fetch_data를 부르면 같은
# 종목·같은 시작일을 동시에 요청해 st.cache_data 미스가 겹치고 같은
# 3년치를 최대 3번씩 다운로드했다(콜드 조회 주식 버킷 구간 26초의
# 주요 원인). 데이터셋 조회를 잠금으로 직렬화하고 실행 내 메모에
# 남겨, 먼저 받은 버킷의 데이터를 나머지 버킷이 그대로 재사용한다.
# 메모는 30분(fetch_data 캐시와 같은 수명)이라 오래된 데이터가
# 백테스트 6시간 캐시보다 더 오래 굳지 않는다.
_BACKTEST_DATASET_GUARD = threading.Lock()
_BACKTEST_DATASET_LOCKS = {}
_BACKTEST_DATASET_MEMO = {}

def _shared_backtest_dataset(names, start):
    """이름 목록의 백테스트 기간+워밍업 데이터를 한 번만 받아 공유한다.

    같은 데이터셋의 동시 호출은 키별 잠금에서 기다렸다가 같은 결과를
    받는다. 잠금을 키별로 나눈 이유: 예전 전역 잠금은 주식 데이터셋
    조회(수십 초) 동안 연금 ETF 데이터셋 조회까지 막아, 두 데이터셋을
    병렬로 받을 수 없었다. 전부 실패하면 메모에 남기지 않아 다음
    호출이 다시 시도한다."""
    key = (tuple(names), normalize_start_date(start))
    with _BACKTEST_DATASET_GUARD:
        lock = _BACKTEST_DATASET_LOCKS.setdefault(key, threading.Lock())
    with lock:
        hit = _BACKTEST_DATASET_MEMO.get(key)
        if hit is not None and time.time() - hit[0] < 1800:
            return hit[1]
        # 야후 종목은 일괄 다운로드, FDR 매크로는 개별 조회 (fetch_many).
        fetched = fetch_many(names, start)
        if fetched:
            now_ts = time.time()
            with _BACKTEST_DATASET_GUARD:
                for old_key in [k for k, v in _BACKTEST_DATASET_MEMO.items()
                                if now_ts - v[0] >= 1800]:
                    del _BACKTEST_DATASET_MEMO[old_key]
                    _BACKTEST_DATASET_LOCKS.pop(old_key, None)
                _BACKTEST_DATASET_MEMO[key] = (now_ts, fetched)
        return fetched

def benchmark_return_series(component_frames):
    """벤치마크 시계열을 수익률 기반으로 만든다 (일별 50/50 재조정).

    예전 방식(정규화 레벨을 평균, mean이 NaN을 건너뜀)은 한국·미국
    휴장일이 달라 한쪽만 거래하는 날 벤치마크가 그 한쪽 지수 레벨로
    튀어 12~16% 점프가 생겼다. 각 구성 지수의 일별 수익률을 구하고
    휴장일은 0%로 채운 뒤 동일 가중 수익률을 복리로 누적한다.
    가격지수 기준이라 배당·환율은 반영되지 않는다."""
    rets = []
    for _f in component_frames:
        if _f is None or _f.empty or "Close" not in _f.columns:
            return None
        _s = pd.Series(_f["Close"]).dropna().astype(float).sort_index()
        if len(_s) < 60:
            return None
        rets.append(_s.pct_change(fill_method=None))
    if not rets:
        return None
    frame = pd.concat(rets, axis=1)
    # 첫 관측 전 수익률 NaN은 0으로 채우지 않는다(구성 지수 시작 전
    # 구간을 벤치마크에 넣지 않기 위해서다). 시작 후 휴장일만 0%.
    started = frame.notna().cummax()
    daily = frame.where(started).fillna(0.0).mean(axis=1)
    daily = daily[started.all(axis=1)]
    if len(daily) < 60:
        return None
    return (1 + daily).cumprod() * 100

def _pit_delisted_frames():
    """상장폐지·피인수 종목 가격 파일 -> {표시명: OHLCV 프레임}.

    야후에 없는 종목이라 국내 13종목(KRX·네이버 수정주가)·해외
    11종목+FOX 프록시(Sina) 원본을 저장소 파일로 보존했다.
    파일이 없으면 빈 dict."""
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    out = {}
    try:
        kr = pd.read_csv(os.path.join(here, "pit_kr_delisted_prices.csv"),
                         dtype={"code": str}, parse_dates=["date"])
        latest_name = {}
        for _y in sorted(PIT_KR_MEMBERS):
            for _code, _name, _mkt in PIT_KR_MEMBERS[_y]:
                latest_name[_code] = _name
        _snap = _pit_snapshot_frame()
        if _snap is not None:
            _kr_snap = _snap[_snap["market"] == "KR"].sort_values("snapshot_date")
            latest_name.update(
                _kr_snap.groupby("code")["name"].last().to_dict())
        kr["code"] = kr["code"].astype(str).str.zfill(6)
        for _code, _g in kr.groupby("code"):
            _disp = pit_kr_display_name(_code, latest_name.get(_code, _code))
            out[_disp] = _g.set_index("date").rename(columns={
                "open": "Open", "high": "High", "low": "Low",
                "close": "Close", "volume": "Volume"})[
                ["Open", "High", "Low", "Close", "Volume"]].sort_index()
    except Exception:
        pass
    try:
        us = pd.read_csv(os.path.join(here, "pit_us_delisted_prices.csv"),
                         parse_dates=["date"])
        for _ticker, _g in us.groupby("ticker"):
            # 구 FOXA(21st Century Fox)는 Class B인 FOX 시리즈로 대체
            _disp = "FOXA" if _ticker == "FOX" else _ticker
            out[_disp] = _g.set_index("date").rename(columns={
                "open": "Open", "high": "High", "low": "Low",
                "close": "Close", "volume": "Volume"})[
                ["Open", "High", "Low", "Close", "Volume"]].sort_index()
    except Exception:
        pass
    return out

def _run_bucket_backtest(bucket_name, universe, fetch_map, benchmark_tickers,
                         rebalance="monthly", bench_fetch_by_name=None,
                         years=3, universe_snapshots=None):
    """버킷 백테스트 공통 실행부 (주식·연금 ETF 공용).

    universe는 화면 표시명 목록, fetch_map은 표시명 -> fetch_data 이름
    (주식=종목명 그대로, ETF=069500.KS 같은 티커), benchmark_tickers는
    동일 비중으로 평균낼 벤치마크 fetch 이름 목록이다.
    years년치+워밍업 450일을 일괄 조회로 직접 받는다(주식 전략 10년,
    연금 ETF 3년). 계산 실패(None)는 예외로 올려 캐시에 남기지
    않는다 — 일시적 조회 실패가 6시간 동안 빈 백테스트로 굳는 것을
    막기 위해서다."""
    # 첫 리밸런싱 시점 점수(120일 윈도우)와 시황 버킷의 과거 레짐
    # (252일 z-score)을 제대로 계산하려면 구간 시작 전 워밍업 데이터가
    # 필요하다. 예전엔 구간만큼만 받아 초기 몇 달은 데이터 부족으로
    # 전 종목 0점(유니버스 순서대로 선정)이었다.
    start = pd.Timestamp.now() - pd.Timedelta(days=years * 365 + 450)
    # 3개 버킷이 같은 데이터셋을 공유한다(합집합 한 번 조회).
    # 시황 버킷의 과거 레짐 팩터도 합집합에 포함돼 있다.
    # fetch 후보가 여럿인 종목(국내 .KS/.KQ)은 1순위만 먼저 받고,
    # 실패한 종목만 2순위를 받는다(합집합 전체를 두 배로 받지 않기).
    def _cands(n):
        _v = fetch_map[n]
        return list(_v) if isinstance(_v, (list, tuple)) else [_v]
    def _ok(_d):
        return (_d is not None and not _d.empty and "Close" in _d.columns
                and _d["Close"].notna().sum() >= 65)
    names = backtest_dataset_names([_cands(n)[0] for n in universe],
                                   benchmark_tickers)
    fetched = _shared_backtest_dataset(names, start)
    _retry = [_cands(n)[1] for n in universe
              if len(_cands(n)) > 1 and not _ok(fetched.get(_cands(n)[0]))]
    if _retry:
        fetched = {**fetched,
                   **_shared_backtest_dataset(tuple(sorted(set(_retry))),
                                              start)}
    ohlcv = {}
    for n in universe:
        for _cand in _cands(n):
            if _ok(fetched.get(_cand)):
                ohlcv[n] = fetched[_cand]
                break
    if universe_snapshots:
        # 상장폐지·피인수 종목은 야후에 없어 보존 파일 가격으로 채운다.
        # FOXA처럼 야후가 다른 회사(현 Fox Corp)를 돌려주는 경우도
        # 파일 가격이 우선이다.
        for _disp, _frame in _pit_delisted_frames().items():
            if _disp in universe:
                _cur = ohlcv.get(_disp)
                if _cur is not None and not _cur.empty:
                    # 보존 파일 구간 뒤에 야후 구간이 이어지면 접합한다
                    # (구 FOXA->현 Fox, 더존비즈온 재상장 등). 겹치는
                    # 구간은 보존 파일이 우선이다.
                    _tail = _cur[_cur.index > _frame.index.max()]
                    ohlcv[_disp] = pd.concat([_frame, _tail]).sort_index() \
                        if not _tail.empty else _frame
                else:
                    ohlcv[_disp] = _frame
    macro = {lab: pd.Series(fetched[mk]["Close"]).dropna()
             for lab, mk in DAILY_BUCKET_MACRO.items() if mk in fetched}
    bench = benchmark_return_series(
        [fetched.get(t) for t in benchmark_tickers])
    regime_hist = None
    if bucket_name == "시황":
        factor_series = {}
        for label, macro_key, sign, weight in REGIME_FACTORS:
            if macro_key == "구리/금":
                continue
            d = fetched.get(macro_key)
            if d is not None and not d.empty:
                factor_series[label] = (pd.Series(d["Close"]).dropna(), sign, weight)
        copper_d, gold_d = fetched.get("구리 선물 (Copper)"), fetched.get("금 선물 (Gold)")
        if copper_d is not None and gold_d is not None:
            ratio = (pd.Series(copper_d["Close"]) / pd.Series(gold_d["Close"])).dropna()
            if len(ratio) >= 20:
                factor_series["구리선물/금선물 비율"] = (ratio, +1, 0.9)
        hist = regime_history_series(factor_series)
        regime_hist = hist if hist is not None and not hist.empty else None
    bench_by_name = None
    if bench_fetch_by_name:
        bench_by_name = {}
        for _nm, _tk in bench_fetch_by_name.items():
            _d = fetched.get(_tk)
            if _d is not None and not _d.empty and "Close" in _d.columns:
                bench_by_name[_nm] = pd.Series(_d["Close"]).dropna().sort_index()
    bt = bucket_backtest(ohlcv, macro, bucket_name, regime_hist, bench, 5, years,
                         rebalance=rebalance, bench_by_name=bench_by_name,
                         universe_snapshots=universe_snapshots)
    if bt is not None:
        bt["regime_applied"] = regime_hist is not None
    if bt is None:
        raise ValueError(f"{bucket_name} 버킷 백테스트 데이터 부족")
    bt["computed_at"] = now_kst_str()
    return bt

@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _cached_bucket_backtest(bucket_name, day_key):
    """주식 전략 백테스트 1개, 최대 6시간 캐시 (키에 날짜 포함).
    10년·2주 간격 리밸런싱, 벤치마크는 S&P500 50% + KOSPI 50%.
    캐시가 살아 있는 동안은 이 함수가 실행되지 않아 데일리 프리페치는
    200일치만 받으면 된다."""
    # 반월 시점 모집단: 선정일 이하 가장 최근 월중·월말 시총 상위
    # 국내100+해외100 안에서만 선정한다(미래 정보 사용 금지).
    universe, _fetch_map, _market_map, _snapshots = pit_backtest_universe()
    # 주식 전략 horizon(2주~1달)에 맞춰 2주 간격 리밸런싱으로 검증한다.
    # 상대강도 전략은 종목 시장 지수(미국 S&P500, 한국 KOSPI)를 쓴다.
    _bench_map = {n: ("^GSPC" if _market_map[n] == "미국" else "^KS11")
                  for n in universe}
    bt = _run_bucket_backtest(bucket_name, universe,
                              _fetch_map, ["^GSPC", "^KS11"],
                              rebalance="biweekly",
                              bench_fetch_by_name=_bench_map,
                              years=STRATEGY_BACKTEST_YEARS,
                              universe_snapshots=_snapshots)
    bt["cache_day"] = day_key
    return bt

# 주식 10년 백테스트 결과 메모(최대 6시간). 데일리 조회는 백테스트를
# 제출·계산하지 않고 이 메모에 이미 있는 결과만 표시한다 — 데일리
# 프리페치·info 조회와 야후 요청을 두고 경쟁하면 콜드 조회가
# 116초로 늘고 info 성공이 29/61로 급락했다(2026-12-23 라이브).
# 계산은 추천종목 탭 버튼(compute_bucket_backtest)에서만 실행한다.
_BACKTEST_RESULT_MEMO = {}
_BACKTEST_RESULT_MEMO_LOCK = threading.Lock()
BACKTEST_RESULT_MEMO_TTL_SEC = 6 * 3600

def peek_bucket_backtest(bucket_name, day_key, now=None):
    """이미 계산된 백테스트 결과만 돌려준다(없으면 None, 계산 안 함)."""
    now_ts = time.time() if now is None else now
    with _BACKTEST_RESULT_MEMO_LOCK:
        hit = _BACKTEST_RESULT_MEMO.get((bucket_name, day_key))
        if hit is not None and now_ts - hit[0] < BACKTEST_RESULT_MEMO_TTL_SEC:
            return hit[1]
    return None

def compute_bucket_backtest(bucket_name, day_key):
    """백테스트를 실제로 계산(6시간 캐시)하고 메모에도 남긴다.
    추천종목 탭 버튼 전용 — 데일리 조회 경로에서는 부르지 않는다."""
    bt = _cached_bucket_backtest(bucket_name, day_key)
    with _BACKTEST_RESULT_MEMO_LOCK:
        _BACKTEST_RESULT_MEMO[(bucket_name, day_key)] = (time.time(), bt)
    return bt

def backtest_state_label(state) -> str:
    """백테스트 상태 -> 화면 표기. 계산 전과 실패를 구분한다."""
    return {"not_run": "아직 계산 안 함",
            "running": "계산 중",
            "done": "계산 완료",
            "failed": "계산 실패"}.get(state, "아직 계산 안 함")

@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _cached_etf_bucket_backtest(bucket_name, day_key):
    """연금 ETF 버킷 백테스트 1개, 최대 6시간 캐시 (주식과 분리).
    벤치마크는 KODEX 200 50% + 종합채권 50% (PENSION_ETF_BENCHMARK_LABEL)."""
    universe = pension_etf_names()
    fetch_map = {n: pension_etf_meta(n)["티커"] for n in universe}
    bt = _run_bucket_backtest(bucket_name, universe, fetch_map,
                              PENSION_ETF_BENCHMARK_TICKERS,
                              years=ETF_BACKTEST_YEARS)
    bt["cache_day"] = day_key
    return bt

def _daily_price_retry(name, start_date):
    """데일리 가격 재시도 1회: fetch_data 캐시/FDR 경로를 우회해 야후에서 직접 받는다.
    야후 간헐적 차단으로 1차 조회가 실패한 종목이 있으면 다시 한 번 시도한다."""
    try:
        if yf is None:
            return None
        df = yf.download(get_yf_ticker(name), start=start_date, progress=False,
                         auto_adjust=False)
        if df is None or df.empty or "Close" not in df.columns:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        return df["Close"].rename(name)
    except Exception:
        return None

@st.cache_data(ttl=3600, show_spinner=False)
def fetch_daily_briefing(backtest_version=BACKTEST_CACHE_VERSION):
    """데일리 브리핑용 데이터를 한 번에 조회(1시간 캐시).
    반환: {"fetched_at", "index_rows", "regime_score", "regime_label",
           "regime_top", "picks_us", "picks_kr", "movers_up", "movers_down",
           "failed", "asof"} — 실패한 항목은 failed에 모아 화면에 알린다.
    지수·레짐·종목 가격을 병렬로 받고, 수급·info도 병렬로 받는다.
    탭을 열 때마다 새로 조회하지 않고 캐시를 재사용한다.
    backtest_version은 캐시 키 전용 인자다 — 백테스트 로직 버전을 올리면
    브리핑 캐시도 함께 무효화돼 옛 백테스트 결과가 남지 않는다."""
    fetched_at = now_kst_str()
    out = {"fetched_at": fetched_at, "index_rows": pd.DataFrame(),
           "regime_score": None, "regime_label": "판단 불가", "regime_top": [],
           "picks_us": pd.DataFrame(), "picks_kr": pd.DataFrame(),
           "movers_up": pd.DataFrame(), "movers_down": pd.DataFrame(),
           "failed": [], "asof": "—", "index_asof": "기준일 미상",
           "regime_asof": "기준일 미상", "picks_asof": "기준일 미상",
           "kr_flow_check": pd.DataFrame(), "kr_flow_failed": [],
           "featured": {"up": [], "down": []}}
    if yf is None:
        out["failed"].append("yfinance 미설치")
        return out
    _t0 = time.time()
    _timings = {}
    universe = DAILY_UNIVERSE_US + DAILY_UNIVERSE_KR
    # 0-0) 주식 10년 백테스트는 데일리 조회에서 제출하지 않는다.
    #    맨 처음에 병렬 제출했더니 10년치 일괄 다운로드가 프리페치·
    #    info 조회와 야후 요청을 두고 경쟁해 콜드 116초·info 29/61로
    #    급락했다(2026-12-23 라이브, 직전 71초·그전 44초). 데일리는
    #    이미 계산된 결과(메모)만 표시하고, 계산은 추천종목 탭 버튼
    #    에서만 실행한다. 연금 ETF 백테스트 제출도 info 조회가 끝난
    #    뒤(아래 5단계 직전)로 미뤄 경쟁을 피한다.
    _bt_day = str(kst_today())
    # 0) 프리페치: 지수·레짐·유니버스(200종목)·버킷 매크로 가격을
    #    이름별 최장 기간 한 번씩, 기간별로 묶어 일괄 다운로드한다.
    #    info(밸류에이션)는 200종목 전부 받지 않고, 1차 점수 상위
    #    후보만 추천 단계에서 따로 조회한다(daily_info_shortlist).
    fetched = {}
    try:
        _now = pd.Timestamp.now()
        _by_days = {}
        for _name, _days in daily_prefetch_plan().items():
            _by_days.setdefault(_days, []).append(_name)
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(fetch_many, _names,
                              _now - pd.Timedelta(days=_days))
                    for _days, _names in _by_days.items()]
            for fut in as_completed(futs):
                try:
                    _res = fut.result()
                except Exception:
                    _res = None
                if isinstance(_res, dict):
                    fetched.update(_res)
    except Exception:
        pass  # 개별 실패는 아래 단계에서 failed로 드러난다
    _timings["price"] = round(time.time() - _t0, 1)
    _timings["prefetch"] = _timings["price"]
    out["universe_basis"] = universe_basis_caption()
    _t_stage = time.time()
    # 1) 지수 한눈에 (최근 30일) — ffill 없는 종가표로 전일 대비를 정확히 계산
    try:
        idx_names = [n for _, n in DAILY_INDEX]
        idx_df = _close_frame_from(fetched, idx_names, days=30)
        if not idx_df.empty:
            rows = daily_index_rows(idx_df)
            label_map = {n: lab for lab, n in DAILY_INDEX}
            rows["자산"] = rows["자산"].map(label_map).fillna(rows["자산"])
            out["index_rows"] = rows
            out["asof"] = str(idx_df.index[-1].date())
            out["index_asof"] = frame_asof_label(idx_df)
    except Exception:
        out["failed"].append("지수 조회 실패")
    # 1-1) 글로벌 마감 카드 + 섹터·테마 ETF 바 (프리페치 재사용, 추가 조회 없음)
    try:
        _card_names = [n for _, n, _ in (GLOBAL_CLOSE_PRIMARY
                                         + GLOBAL_CLOSE_SECONDARY)]
        _card_df = _close_frame_from(fetched, _card_names, days=30)
        out["global_primary"] = daily_card_rows(_card_df,
                                                GLOBAL_CLOSE_PRIMARY)
        out["global_secondary"] = daily_card_rows(_card_df,
                                                  GLOBAL_CLOSE_SECONDARY)
        _etf_df = _close_frame_from(
            fetched, [tk for tk, _ in SECTOR_THEME_ETFS], days=30)
        out["sector_etf_rows"] = sector_etf_bar_rows(_etf_df)
        _etf_asofs = [r["기준일"] for r in out["sector_etf_rows"]
                      if r["기준일"]]
        out["sector_etf_asof"] = (f"{max(_etf_asofs)} 종가 기준"
                                  if _etf_asofs else "기준일 미상")
    except Exception:
        out["global_primary"] = daily_card_rows(None, GLOBAL_CLOSE_PRIMARY)
        out["global_secondary"] = daily_card_rows(None,
                                                  GLOBAL_CLOSE_SECONDARY)
        out["sector_etf_rows"] = sector_etf_bar_rows(None)
        out["sector_etf_asof"] = "기준일 미상"
        out["failed"].append("글로벌 마감 카드 계산 실패")
    # 2) 레짐 점수 요약 — 탭2와 같은 팩터·계산 재사용 (450일, 프리페치 재사용)
    try:
        fetch_keys = [mk for _, mk, _, _ in REGIME_FACTORS if mk != "구리/금"] + ["구리 선물 (Copper)"]
        series_by_key = {}
        for mk in fetch_keys:
            d = fetched.get(mk)
            if d is not None and not d.empty:
                series_by_key[mk] = _slice_days(d["Close"], DAILY_REGIME_DAYS)
        factor_series = {}
        for label, macro_key, sign, weight in REGIME_FACTORS:
            if macro_key == "구리/금":
                continue
            if macro_key in series_by_key:
                factor_series[label] = (series_by_key[macro_key], sign, weight)
        copper, gold = series_by_key.get("구리 선물 (Copper)"), series_by_key.get("금 선물 (Gold)")
        if copper is not None and gold is not None:
            ratio = (copper / gold).dropna()
            if len(ratio) >= 20:
                factor_series["구리선물/금선물 비율"] = (ratio, +1, 0.9)
        score, detail = compute_regime_score(factor_series)
        if factor_series:
            out["regime_asof"] = frame_asof_label(
                pd.DataFrame({k: v[0] for k, v in factor_series.items()}),
                kind="결정값")
        out["regime_score"] = score
        out["regime_label"] = regime_label(score)
        if detail is not None and not detail.empty:
            top = detail.reindex(detail["기여도"].abs().sort_values(ascending=False).index).head(3)
            out["regime_top"] = [(r["지표"], round(float(r["기여도"]), 2), round(float(r["z-score"]), 2))
                                 for _, r in top.iterrows()]
    except Exception:
        out["failed"].append("레짐 계산 실패")
    _timings["index_regime"] = round(time.time() - _t_stage, 1)
    _t_stage = time.time()
    # 3) 추천 종목: 프리페치한 가격(200일, 최근 120일 슬라이스) + 수급 + info
    ohlcv_win = {}
    try:
        start120 = pd.Timestamp.now() - pd.Timedelta(days=120)
        ohlcv_win = {n: fetched[n] for n in universe if n in fetched}
        _series = {}
        for n in universe:
            d = ohlcv_win.get(n)
            if d is None:
                continue
            s120 = d.loc[d.index >= start120.normalize(), "Close"]
            if not s120.empty:
                _series[n] = s120
        prices = (pd.DataFrame(_series).sort_index()
                  if _series else pd.DataFrame())
        # 1차 조회에서 빠진 종목은 야후 직접 경로로 1회 재시도한다.
        # fetch_many가 이미 개별 폴백을 했으므로, 대량 실패 시 재시도가
        # 조회 시간을 폭발시키지 않게 시총 순위 앞쪽 30개까지만 한다.
        missing = [n for n in universe if n not in prices.columns][:30]
        if missing:
            with ThreadPoolExecutor(max_workers=8) as ex:
                futs = {ex.submit(_daily_price_retry, n, start120): n for n in missing}
                for fut in as_completed(futs):
                    try:
                        s = fut.result()
                    except Exception:
                        s = None
                    if s is not None and not s.empty:
                        prices = prices.join(s, how="outer") if not prices.empty else s.to_frame()
            prices = prices.sort_index()

        # 수급은 받아 둔 가격으로 로컬 계산(요약 전용 고속 경로, 값은
        # flow_indicators 요약과 같다). 가격 조회가 실패한 종목은
        # 수급도 계산하지 않는다(추가 개별 조회로 시간을 늘리지 않음).
        flow_by, info_by = {}, {}
        for name in universe:
            try:
                d3 = ohlcv_win.get(name)
                df = (d3.loc[d3.index >= start120.normalize()]
                      if d3 is not None else None)
                summ = flow_summary_fast(df) if df is not None else {}
            except Exception:
                summ = {}
            flow_by[name] = summ
        # 1차 점수(밸류에이션 제외)로 전 종목을 줄 세우고, 상위 후보만
        # info를 조회해 최종 점수에 밸류에이션을 반영한다.
        _prelim_rows, _flow_rows = [], []
        for name in universe:
            if name not in prices.columns:
                out["failed"].append(f"{name} 가격 조회 실패")
                continue
            _m0 = daily_pick_metrics(prices[name], flow_by.get(name, {}), None)
            if _m0 is None:
                out["failed"].append(f"{name} 데이터 부족(65일 미만)")
                continue
            _market = "미국" if name in DAILY_UNIVERSE_US else "한국"
            _prelim_rows.append({
                "종목": name, "시장": _market,
                "점수": daily_pick_score(_m0, out["regime_score"])[0]})
            _flow_rows.append({
                "종목": name, "시장": _market,
                "점수": bucket_flow_score(_m0, out["regime_score"])[0]})
        _shortlist = daily_info_shortlist(_prelim_rows, _flow_rows)
        _t_info = time.time()
        if _shortlist:
            # info 워커가 많거나 다른 일괄 다운로드와 겹치면 야후가
            # 빈 응답을 주는 정황(2026-12-18 미국 info 전멸,
            # 2026-12-23 백테스트 경쟁으로 29/61)이라 1차는 4개로
            # 줄이고, 실패 종목만 쉬었다가 워커 2개로 재시도한다.
            # 전부 성공하면 재시도 없음.
            with ThreadPoolExecutor(max_workers=4) as ex:
                _ifuts = {ex.submit(_fetch_daily_info, n): n
                          for n in _shortlist}
                for _fut in as_completed(_ifuts):
                    try:
                        info_by[_ifuts[_fut]] = _fut.result()
                    except Exception:
                        info_by[_ifuts[_fut]] = None
            _retry = daily_info_retry_names(info_by, _shortlist)
            out["info_retried"] = len(_retry)
            out["info_recovered"] = 0
            # 재시도는 최대 2라운드: 야후가 순간적으로 막힌 경우 짧은
            # 쉼으로는 복구가 안 돼(2026-12-23 재시도 33종목 중 0 복구)
            # 2라운드는 더 길게 쉬고 다시 시도한다(쉼 합계 11초->7초,
            # 구조적 결측 종목 때문에 데일리가 그만큼 늦어지는 것 완화). 실패는 캐시에
            # 굳히지 않으므로(_fetch_daily_info) 다음 브리핑에서도
            # 다시 조회된다.
            for _pause_sec in (2, 5):
                if not _retry:
                    break
                time.sleep(_pause_sec)
                with ThreadPoolExecutor(max_workers=2) as ex:
                    _rfuts = {ex.submit(_fetch_daily_info, n): n
                              for n in _retry}
                    for _fut in as_completed(_rfuts):
                        try:
                            _row = _fut.result()
                        except Exception:
                            _row = None
                        if info_row_usable(_row):
                            info_by[_rfuts[_fut]] = _row
                            out["info_recovered"] += 1
                _retry = daily_info_retry_names(info_by, _shortlist)
            out["info_failed"] = daily_info_retry_names(info_by, _shortlist)
        _timings["info"] = round(time.time() - _t_info, 1)
        out["info_coverage"] = daily_info_coverage(info_by, _shortlist)
        out["info_shortlist_n"] = len(_shortlist)
        picks = []
        for name in _shortlist:
            metrics = daily_pick_metrics(prices[name], flow_by.get(name, {}),
                                         info_by.get(name))
            if metrics is None:
                continue
            score, reasons, cautions = daily_pick_score(metrics, out["regime_score"])
            picks.append({
                "종목": name,
                "회사명": US_COMPANY_NAME.get(name, name),
                "시장": "미국" if name in DAILY_UNIVERSE_US else "한국",
                "데일리 점수": round(score, 1),
                "1개월(%)": round(metrics["1개월 수익률(%)"], 1) if not np.isnan(metrics["1개월 수익률(%)"]) else np.nan,
                "3개월(%)": round(metrics["3개월 수익률(%)"], 1) if not np.isnan(metrics["3개월 수익률(%)"]) else np.nan,
                "MFI": round(metrics["MFI14"], 0) if not np.isnan(metrics["MFI14"]) else np.nan,
                "CMF": round(metrics["CMF20"], 2) if not np.isnan(metrics["CMF20"]) else np.nan,
                "RVOL": round(metrics["RVOL"], 1) if not np.isnan(metrics["RVOL"]) else np.nan,
                "Fwd PER": round(metrics["Fwd PER"], 1) if not np.isnan(metrics["Fwd PER"]) else np.nan,
                "ROE(%)": round(metrics["ROE(%)"], 0) if not np.isnan(metrics["ROE(%)"]) else np.nan,
                "근거": " · ".join(reasons) if reasons else "—",
                "주의": " · ".join(cautions) if cautions else "—",
            })
        if not prices.empty:
            out["picks_asof"] = frame_asof_label(prices)
        picks_df = pd.DataFrame(picks)
        if not picks_df.empty:
            picks_df = picks_df.sort_values("데일리 점수", ascending=False).reset_index(drop=True)
            # 추천 총 10종목: 시장별 상위 5개씩. 한 시장이 5개 미만이면 다른 시장으로
            # 채우지 않고, 부족한 만큼을 화면에 그대로 알린다(가짜 채우기 금지).
            out["picks_us"] = daily_top_picks(picks_df, "미국", 5)
            out["picks_kr"] = daily_top_picks(picks_df, "한국", 5)
            # 4) 급등/급락: 같은 유니버스 전일 대비 (양수만 급등, 음수만 급락)
            chg = daily_index_rows(prices)
            chg = chg.rename(columns={"자산": "종목", "전일 대비(%)": "전일 대비(%)"})
            chg = chg.sort_values("전일 대비(%)", ascending=False)
            out["movers_up"], out["movers_down"] = daily_movers(chg)
            # 4-0) 규칙형 특징주 카드: 받아 둔 등락률·RVOL·종가만으로
            # 분류한다(추가 조회 없음). 뉴스 이유는 확인되지 않아
            # 표시하지 않고, 실패해도 추천·시총 카드는 계속 진행한다.
            try:
                _near_high = {}
                for _n in chg["종목"]:
                    _d = ohlcv_win.get(_n)
                    if _d is not None and "Close" in _d.columns:
                        _near_high[_n] = near_high_pct_from_closes(
                            _d["Close"].tolist())
                out["featured"] = featured_card_rows(
                    chg, flow_by, _near_high, top_n=3,
                    market_by={n: ("미국" if n in DAILY_UNIVERSE_US
                                   else "한국") for n in universe})
            except Exception:
                out["featured"] = {"up": [], "down": []}
                out["failed"].append("특징주 카드 계산 실패")
            # 한국 추천 상위 5개만 네이버 실수급으로 교차확인한다.
            # 전체 유니버스가 아니라 추천 종목만 조회해 시간을 아끼고,
            # fetch_investor_flows 자체도 1시간 캐시다.
            if out["picks_kr"] is not None and not out["picks_kr"].empty:
                _kr_names = tuple(out["picks_kr"]["종목"].tolist())
                _inv_table, _inv_failed = fetch_investor_flows(_kr_names)
                out["kr_flow_check"] = daily_kr_flow_check(
                    out["picks_kr"], _inv_table)
                out["kr_flow_failed"] = _inv_failed
            # 4-1) 시가총액 상위 카드: 스냅샷 순위 앞쪽 12+12종목.
            # info는 추천 shortlist에 이미 있는 종목을 재사용하고,
            # 빠진 종목만 추가 조회한다(성공 행 24시간 캐시라 재조회
            # 때는 대부분 캐시 히트). 등락률은 받아 둔 가격 재사용.
            _t_mcap = time.time()
            try:
                _mcap_us_names = DAILY_UNIVERSE_US[:MCAP_CARD_N]
                _mcap_kr_names = DAILY_UNIVERSE_KR[:MCAP_CARD_N]
                _mcap_need = [n for n in _mcap_us_names + _mcap_kr_names
                              if not (info_by.get(n) or {}).get("marketCap")]
                if _mcap_need:
                    with ThreadPoolExecutor(max_workers=4) as ex:
                        _mfuts = {ex.submit(_fetch_daily_info, n, True): n
                                  for n in _mcap_need}
                        for _fut in as_completed(_mfuts):
                            try:
                                _row = _fut.result()
                            except Exception:
                                _row = None
                            if _row:
                                info_by[_mfuts[_fut]] = _row
                _chg_rows = daily_index_rows(prices)
                _chg_by = {r["자산"]: (r["전일 대비(%)"], r["기준일"])
                           for _, r in _chg_rows.iterrows()}
                out["mcap_us"] = mcap_card_rows(_mcap_us_names, info_by,
                                                _chg_by, "미국")
                out["mcap_kr"] = mcap_card_rows(_mcap_kr_names, info_by,
                                                _chg_by, "한국")
            except Exception:
                out["mcap_us"] = mcap_card_rows(DAILY_UNIVERSE_US[:MCAP_CARD_N],
                                                {}, {}, "미국")
                out["mcap_kr"] = mcap_card_rows(DAILY_UNIVERSE_KR[:MCAP_CARD_N],
                                                {}, {}, "한국")
                out["failed"].append("시가총액 카드 조회 실패")
            _timings["mcap"] = round(time.time() - _t_mcap, 1)
    except Exception:
        out["failed"].append("추천 종목 조회 실패")
    _timings["picks"] = round(time.time() - _t_stage, 1)
    _t_stage = time.time()
    # 연금 ETF 백테스트는 info·시총 조회가 끝난 지금 제출한다. 브리핑
    # 맨 처음에 제출하면 프리페치·info와 야후 요청을 두고 경쟁한다.
    # 제출 후에는 버킷 오늘 점수 계산(CPU)과 겹쳐 돌고, ETF 구간에서
    # 수거한다.
    _etf_bt_ex = ThreadPoolExecutor(max_workers=3)
    _etf_bt_futs = {_etf_bt_ex.submit(_cached_etf_bucket_backtest, _bn,
                                      backtest_cache_key(f"ETF-{_bn}", _bt_day)): _bn
                    for _bn in ("기술적", "시황", "매크로")}
    # 5) 추천 버킷: 오늘의 버킷별 상위 종목. 오늘 점수는 프리페치한
    #    200일치로 계산하고, 주식 10년 백테스트는 여기서 계산하지
    #    않는다(이미 계산된 메모 결과만 아래에서 붙인다).
    out["buckets"] = {}
    try:
        # 3) 추천 종목 조회가 실패했으면 flow_by/info_by가 없을 수 있다.
        flow_by = locals().get("flow_by", {})
        info_by = locals().get("info_by", {})
        prices = locals().get("prices", pd.DataFrame())
        # ohlcv_win은 추천 단계에서 이미 받아 둔 200일치를 재사용한다(중복 조회 제거).
        ohlcv_win = locals().get("ohlcv_win", {})
        macro_today = {}
        for lab, mk in DAILY_BUCKET_MACRO.items():
            d = fetched.get(mk)
            if d is not None and not d.empty and "Close" in d.columns:
                macro_today[lab] = pd.Series(d["Close"]).dropna()
        # 주식 백테스트는 데일리에서 계산하지 않는다(위 0-0). 여기서는
        # 오늘 점수만 계산한다.
        _t_today = time.time()
        # 상대강도 전략용 시장 지수 종가 (프리페치 재사용)
        bench_today = {}
        for _mkt, _tk in (("미국", "^GSPC"), ("한국", "^KS11")):
            _bd = fetched.get(_tk)
            bench_today[_mkt] = (pd.Series(_bd["Close"]).dropna()
                                 if _bd is not None and not _bd.empty
                                 and "Close" in _bd.columns else None)
        # 오늘의 전략별 점수 (최근 120일 윈도우, horizon 2주~1달)
        for _sdef in STRATEGY_DEFS:
            bucket_name, rule = _sdef["이름"], _sdef["규칙"]
            rows = []
            for name in universe:
                if name not in prices.columns:
                    continue
                w = ohlcv_win.get(name)
                win = w.tail(120) if w is not None and not w.empty else None
                if win is None or len(win) < 65:
                    win = pd.DataFrame({"Close": prices[name]})
                if bucket_name == "기술적":
                    sc, rs, cs = bucket_technical_score(win["Close"])
                elif bucket_name == "시황":
                    m = daily_pick_metrics(win["Close"],
                                           flow_by.get(name, {}), info_by.get(name))
                    if m is None:
                        continue
                    sc, rs, cs = bucket_flow_score(m, out["regime_score"])
                elif bucket_name == "상대강도":
                    _mkt = "미국" if name in DAILY_UNIVERSE_US else "한국"
                    sc, rs, cs = bucket_rs_score(win["Close"],
                                                 bench_today.get(_mkt))
                elif bucket_name == "낙폭과대 반등":
                    sc, rs, cs = bucket_rebound_score(win["Close"])
                elif bucket_name == "신고가 돌파":
                    sc, rs, cs = bucket_breakout_score(win)
                elif bucket_name == "거래량 급증":
                    sc, rs, cs = bucket_volsurge_score(win)
                elif bucket_name == "저변동 방어":
                    sc, rs, cs = bucket_lowvol_score(win["Close"])
                else:
                    sc, rs, cs, _ = bucket_macro_score(
                        win["Close"], macro_today, {"미국 10년물 금리": "diff"})
                rows.append({"종목": name,
                             "회사명": US_COMPANY_NAME.get(name, name),
                             "시장": "미국" if name in DAILY_UNIVERSE_US else "한국",
                             "버킷 점수": round(float(sc), 1),
                             "근거": " · ".join(rs) if rs else "—",
                             "주의": " · ".join(cs) if cs else "—"})
            bdf = pd.DataFrame(rows)
            if bdf.empty:
                out["buckets"][bucket_name] = {"rule": rule, "picks": pd.DataFrame(),
                                               "backtest": None}
                continue
            bdf = bdf.sort_values("버킷 점수", ascending=False).reset_index(drop=True)
            # 추천종목 탭에서 시장별 상위 5개씩 보여준다(데일리 탭은
            # 전략별 1위만 간추려 표시).
            top = pd.concat([
                daily_top_picks(bdf.assign(**{"데일리 점수": bdf["버킷 점수"]}), "미국", 5),
                daily_top_picks(bdf.assign(**{"데일리 점수": bdf["버킷 점수"]}), "한국", 5),
            ], ignore_index=True) if not bdf.empty else pd.DataFrame()
            out["buckets"][bucket_name] = {"rule": rule, "picks": top, "backtest": None}
        _timings["bucket_today"] = round(time.time() - _t_today, 1)
        # 백테스트는 이미 계산된 메모 결과만 붙인다(계산·제출 없음).
        # 메모에 없으면 "아직 계산 안 함" 상태로 남기고, 계산은
        # 추천종목 탭 버튼에서만 실행한다. 데일리 조회가 10년치
        # 다운로드와 경쟁하지 않게 하기 위함이다(위 0-0).
        _t_bt_peek = time.time()
        out["backtest_pending"] = []
        for _b in STRATEGY_NAMES:
            if _b not in out["buckets"] \
                    or out["buckets"][_b]["picks"].empty:
                continue
            _bt = peek_bucket_backtest(
                _b, backtest_cache_key(_b, _bt_day))
            if _bt is None:
                out["backtest_pending"].append(_b)
            else:
                out["buckets"][_b]["backtest"] = _bt
        _timings["bucket_backtest"] = round(time.time() - _t_bt_peek, 1)
    except Exception:
        out["failed"].append("추천 버킷 계산 실패")
    _timings["buckets"] = round(time.time() - _t_stage, 1)
    _t_stage = time.time()
    # 6) 연금계좌용 국내상장 ETF 버킷 — 주식 추천과 완전히 분리한다.
    #    방법론은 주식 버킷과 동일(기술적/시황/매크로), 유니버스만
    #    국내상장 ETF 41개(레버리지·인버스 제외)다. 오늘 점수용 가격은
    #    프리페치에서 이미 받아 왔고, 3년 백테스트는 info 조회가 끝난
    #    뒤(5단계 직전)에 제출돼 버킷 오늘 점수 계산과 겹쳐 돌고 있다.
    out["etf_buckets"] = {}
    out["etf_failed"] = []
    out["etf_asof"] = "기준일 미상"
    try:
        _etf_names = pension_etf_names()
        _etf_ohlcv = {n: fetched[pension_etf_meta(n)["티커"]]
                      for n in _etf_names
                      if pension_etf_meta(n)["티커"] in fetched}
        out["etf_failed"] = [n for n in _etf_names if n not in _etf_ohlcv]
        if _etf_ohlcv:
            out["etf_asof"] = frame_asof_label(_close_frame_from(
                {pension_etf_meta(n)["티커"]: d
                 for n, d in _etf_ohlcv.items()},
                [pension_etf_meta(n)["티커"] for n in _etf_ohlcv]))
        _macro_today = locals().get("macro_today") or {}
        if not _macro_today:
            for lab, mk in DAILY_BUCKET_MACRO.items():
                d = fetched.get(mk)
                if d is not None and not d.empty and "Close" in d.columns:
                    _macro_today[lab] = pd.Series(d["Close"]).dropna()
        for bucket_name, rule in [
                ("기술적", "추세·모멘텀·RSI·이평 배열로 고른다. RSI 40~70 적정 구간에 가점."),
                ("시황", "현재 레짐(Risk-On/Off)에 맞는 수급 ETF. CMF·MFI·거래량 급증·OBV + 레짐 적합."),
                ("매크로", "ETF의 매크로 민감도 × 최근 20일 매크로 방향이 맞는 ETF.")]:
            rows = []
            for name in _etf_names:
                df_etf = _etf_ohlcv.get(name)
                if df_etf is None:
                    continue
                win = df_etf.tail(120)
                if len(win) < 65:
                    continue
                if bucket_name == "기술적":
                    sc, rs, cs = bucket_technical_score(win["Close"])
                elif bucket_name == "시황":
                    try:
                        _summ, _ = flow_indicators(win)
                    except Exception:
                        _summ = {}
                    m = daily_pick_metrics(win["Close"], _summ, None)
                    if m is None:
                        continue
                    sc, rs, cs = bucket_flow_score(m, out["regime_score"])
                else:
                    sc, rs, cs, _ = bucket_macro_score(
                        win["Close"], _macro_today, {"미국 10년물 금리": "diff"})
                _meta = pension_etf_meta(name)
                _cautions = list(cs)
                _asset_note = etf_asset_caution(_meta["자산군"])
                if _asset_note:
                    _cautions.append(_asset_note)
                rows.append({"ETF": name, "코드": _meta["코드"],
                             "자산군": _meta["자산군"],
                             "버킷 점수": round(float(sc), 1),
                             "근거": " · ".join(rs) if rs else "—",
                             "주의": " · ".join(_cautions) if _cautions else "—"})
            edf = pd.DataFrame(rows)
            top = (edf.sort_values("버킷 점수", ascending=False)
                   .head(5).reset_index(drop=True)
                   if not edf.empty else pd.DataFrame())
            out["etf_buckets"][bucket_name] = {
                "rule": rule, "picks": top, "backtest": None,
                "concentration": etf_concentration_note(top)}
        # info 조회 뒤에 제출한 ETF 백테스트 수거. 오늘 추천이 빈
        # 버킷은 버린다(캐시만 데워진 셈).
        for _fut in as_completed(_etf_bt_futs):
            _b = _etf_bt_futs[_fut]
            try:
                _bt = _fut.result()
            except Exception:
                _bt = None
            if _b not in out["etf_buckets"] \
                    or out["etf_buckets"][_b]["picks"].empty:
                continue
            if _bt is None:
                out["failed"].append(f"연금 ETF {_b} 버킷 백테스트 데이터 부족")
            out["etf_buckets"][_b]["backtest"] = _bt
    except Exception:
        out["failed"].append("연금 ETF 버킷 계산 실패")
    _timings["etf"] = round(time.time() - _t_stage, 1)
    _etf_bt_ex.shutdown(wait=False)
    out["timings"] = _timings
    out["elapsed_sec"] = round(time.time() - _t0, 1)
    return out

# ============================================================
# 2-1. 덕칠이 챗봇 (데이터 기반 규칙형 답변)
# ============================================================
# 이 챗봇은 LLM이 아니다. Muse 대화 에이전트(덕칠이)를 공개 Streamlit
# 앱에 직접 임베드할 API/키가 현재 구성에 없어, 대시보드가 이미 계산한
# 실제 데이터(데일리 브리핑)에 근거해 규칙으로 답한다. 덕칠이 본인인 척
# 하지 않고, 데이터에 없는 질문은 모른다고 답한다. 깊은 해석이 필요하면
# 아래 스냅샷 텍스트를 Muse 채팅에 붙여넣어 맥락을 이어간다.
CHATBOT_SUGGESTIONS = [
    "오늘 시장 한줄 요약해줘",
    "오늘 레짐 왜 Risk-Off야?",
    "추천종목 왜 뽑혔어?",
    "백테스트 승률 근거 보여줘",
    "삼성전자 수급 어때?",
    "연금 ETF 추천 보여줘",
]

def _chat_is_nan(v) -> bool:
    return v is None or (isinstance(v, float) and np.isnan(v))

def _chat_num(v, digits=2, sign=False) -> str:
    if _chat_is_nan(v):
        return "—"
    fmt = f"{{:+,.{digits}f}}" if sign else f"{{:,.{digits}f}}"
    return fmt.format(float(v))

def _chat_frac_pct(v, digits=1) -> str:
    """소수 수익률(0.123) -> '+12.3%'. 결측이면 '—'."""
    if _chat_is_nan(v):
        return "—"
    return f"{float(v) * 100:+,.{digits}f}%"

def _chat_eok(v) -> str:
    """억원 단위 금액 -> '1조 3,243억원' / '-5,665억원' 표기."""
    if _chat_is_nan(v):
        return "—"
    v = float(v)
    sign = "-" if v < 0 else "+"
    a = abs(v)
    if a >= 10000:
        jo, eok = int(a // 10000), int(round(a % 10000))
        return f"{sign}{jo}조 {eok:,}억원" if eok else f"{sign}{jo}조원"
    return f"{sign}{a:,.0f}억원"

def _chat_df(brief, key):
    df = (brief or {}).get(key)
    return df if df is not None and hasattr(df, "empty") else pd.DataFrame()

def chatbot_intent(question, stock_names=None) -> dict:
    """질문 -> {intent, stock, bucket}. 순수 함수(테스트 가능).

    intent: regime / picks / backtest / flow / market / stock / help / unknown.
    종목명은 stock_names(유니버스+한국 종목명)에서 긴 이름부터 찾는다.
    짧은 미국 티커(V·MA 등)는 대문자 토큰일 때만 종목으로 본다 —
    영어 단어 속 글자를 종목으로 오인하지 않기 위해서다."""
    q = str(question or "").strip()
    ql = q.lower()
    stock = None
    for name in sorted([str(n) for n in (stock_names or []) if n],
                       key=len, reverse=True):
        if name.isascii():
            if len(name) <= 3:
                hit = re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", q)
            else:
                hit = re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])",
                                q, flags=re.IGNORECASE)
            if hit:
                stock = name
                break
        elif name in q:
            stock = name
            break
    bucket = None
    for b in STRATEGY_NAMES:
        if b in q:
            bucket = b
            break
    if bucket is None and ("낙폭" in q or "반등" in q):
        bucket = "낙폭과대 반등"
    if bucket is None and "신고가" in q:
        bucket = "신고가 돌파"
    if bucket is None and "거래량" in q and "급증" in q:
        bucket = "거래량 급증"
    if bucket is None and "저변동" in q:
        bucket = "저변동 방어"
    if any(k in q for k in ("내일", "오를까", "내릴까", "전망", "예측",
                            "사도 돼", "사야", "팔아야", "목표가")):
        # 미래 예측·매매 판단은 데이터로 답할 수 없다. 현재 데이터 답변으로
        # 슬쩍 바꿔 답하지 않고 unknown으로 솔직히 거절한다.
        intent = "unknown"
    elif any(k in q for k in ("도움", "뭘 물어", "무엇을 물어", "사용법", "기능")):
        intent = "help"
    elif "etf" in ql or "연금" in q:
        # 연금 ETF는 주식 추천과 분리된 섹션이라 의도도 따로 둔다.
        intent = ("etf_backtest" if any(k in ql for k in (
            "백테스트", "승률", "backtest", "과거 성과", "리밸런싱"))
            else "etf_picks")
    elif any(k in ql for k in ("백테스트", "승률", "backtest", "과거 성과",
                               "리밸런싱")):
        intent = "backtest"
    elif any(k in q for k in ("수급", "외국인", "기관", "순매수", "순매도")):
        intent = "flow"
    elif any(k in ql for k in ("레짐", "risk-off", "risk-on", "risk off",
                               "risk on", "위험선호", "위험회피")):
        intent = "regime"
    elif any(k in q for k in ("추천", "뽑혔", "뽑힌", "선정", "버킷")):
        intent = "picks"
    elif any(k in ql for k in ("시장", "요약", "지수", "코스피", "코스닥",
                               "s&p", "나스닥", "다우", "환율", "원/달러",
                               "vix", "금리", "오늘 어때")):
        intent = "market"
    elif stock:
        intent = "stock"
    else:
        intent = "unknown"
    return {"intent": intent, "stock": stock, "bucket": bucket}

def _chat_flow_lines(row) -> list:
    """투자자 실수급 행(dict 또는 Series) -> 답변 줄 목록."""
    if row is None:
        return []
    get = row.get if hasattr(row, "get") else lambda k, d=None: d
    lines = [f"- 판정(최근 5거래일): **{get('판정(최근5일)', '판정 불가')}** "
             f"(기준일 {get('기준일', '—')})",
             f"- 외국인 5일 {_chat_eok(get('외국인 5일 추정금액(억원)'))} · "
             f"기관 5일 {_chat_eok(get('기관 5일 추정금액(억원)'))} · "
             f"개인 5일 {_chat_eok(get('개인 5일 추정금액(억원)'))}"]
    if not _chat_is_nan(get("외국인 10일 추정금액(억원)")):
        lines.append(f"- 외국인 10일 {_chat_eok(get('외국인 10일 추정금액(억원)'))} · "
                     f"기관 10일 {_chat_eok(get('기관 10일 추정금액(억원)'))}")
    if get("외국인 연속") and get("외국인 연속") != "—":
        lines.append(f"- 외국인 {get('외국인 연속')}")
    if not _chat_is_nan(get("외국인보유율(%)")):
        lines.append(f"- 외국인 보유율 {_chat_num(get('외국인보유율(%)'), 1)}%")
    if get("교차확인"):
        lines.append(f"- 교차확인: {get('교차확인')}")
    return lines

def _chat_pick_line(r, score_col="데일리 점수") -> str:
    line = (f"- **{r['종목']}** ({_chat_num(r.get(score_col), 1)}점): "
            f"{r.get('근거', '—')}")
    if r.get("주의") and r.get("주의") != "—":
        line += f"  \n  ⚠️ 주의: {r['주의']}"
    return line

def chatbot_answer(question, brief, flow_row=None, stock_names=None) -> str:
    """질문 + 데일리 브리핑 dict -> 실제 계산 데이터 근거 답변(마크다운).

    brief가 없으면 조회가 필요하다고 안내한다. 데이터에 없는 내용은
    지어내지 않고 모른다고 답한다. flow_row는 특정 한국 종목의 네이버
    실수급 행(선택)이다."""
    parsed = chatbot_intent(question, stock_names)
    intent, stock, bucket = parsed["intent"], parsed["stock"], parsed["bucket"]
    examples = " · ".join(f'"{s}"' for s in CHATBOT_SUGGESTIONS)
    if intent == "help":
        return ("저는 대시보드가 계산한 실제 데이터로만 답하는 규칙형 챗봇이에요. "
                "예를 들어 이렇게 물어보세요:\n\n"
                + "\n".join(f"- {s}" for s in CHATBOT_SUGGESTIONS)
                + "\n\n종목명을 넣으면 추천·버킷·수급 데이터에서 찾아 답합니다. "
                  "깊은 해석은 아래 '덕칠이(Muse)에게 물어보기' 스냅샷을 "
                  "Muse 채팅에 붙여넣어 주세요.")
    if not brief:
        return ("아직 오늘 데이터를 조회하지 않았어요. 질문을 다시 보내거나 "
                "아래 데이터 불러오기 버튼을 누르면 데일리 자료(지수·레짐·"
                "추천·백테스트·실수급)를 조회해서 답할게요.")
    footer = (f"\n\n---\n조회 시각 {brief.get('fetched_at', '—')} KST · "
              f"지수 {brief.get('index_asof', '기준일 미상')} · "
              "출처: Yahoo Finance · FinanceDataReader(FRED) · 네이버 금융(실수급) · "
              "투자 자문이 아닙니다.")
    if intent in ("etf_picks", "etf_backtest"):
        etf_buckets = brief.get("etf_buckets") or {}
        if not etf_buckets:
            return ("연금 ETF 버킷 데이터를 계산하지 못했어요. "
                    "데일리 탭에서 다시 조회해 주세요.") + footer
        names = [bucket] if bucket in etf_buckets else list(etf_buckets)
        if intent == "etf_picks":
            lines = ["연금계좌용 국내상장 ETF 추천이에요. 주식 추천과 섞지 않은 "
                     "별도 섹션이고, 레버리지·인버스 ETF는 제외했어요. "
                     f"ETF 가격 {brief.get('etf_asof', '기준일 미상')} 기준입니다."]
            for name in names:
                b = etf_buckets.get(name) or {}
                lines.append(f"\n**{name} 버킷** — {b.get('rule', '')}")
                picks_e = b.get("picks")
                if picks_e is None or picks_e.empty:
                    lines.append("- 이 버킷의 ETF 추천을 계산하지 못했어요.")
                    continue
                for _, r in picks_e.iterrows():
                    lines.append(
                        f"- **{r['ETF']}** ({r.get('코드', '—')}, "
                        f"{r.get('자산군', '—')}, "
                        f"{_chat_num(r.get('버킷 점수'), 1)}점): "
                        f"{r.get('근거', '—')}")
                    if r.get("주의") and r["주의"] != "—":
                        lines.append(f"  ⚠️ 주의: {r['주의']}")
                if b.get("concentration"):
                    lines.append(b["concentration"])
            lines.append("\n계좌 종류(연금저축/IRP)에 따라 위험자산 한도·매수 "
                         "가능 범위가 다를 수 있어 실제 계좌에서 확인이 "
                         "필요합니다.")
            return "\n".join(lines) + footer
        lines = ["연금 ETF 버킷 백테스트 요약이에요. 같은 규칙으로 월말 "
                 "리밸런싱, 동일 비중 상위 5개, 벤치마크는 "
                 f"{PENSION_ETF_BENCHMARK_LABEL}입니다. 유니버스가 주식·채권·금 "
                 "혼합이라 단일 주식지수 대신 주식/채권 혼합으로 비교해요."]
        for name in names:
            bt = (etf_buckets.get(name) or {}).get("backtest")
            if bt is None:
                lines.append(f"\n**{name} 버킷**: 데이터 부족으로 계산하지 못했어요.")
                continue
            stt = bt.get("stats") or {}
            lines.append(
                f"\n**{name} 버킷** ({bt.get('start', '—')} ~ {bt.get('end', '—')}, "
                f"{bt.get('months', 0)}개월)")
            lines.append(
                f"- 누적 수익률 {_chat_frac_pct(stt.get('total_return'))} · "
                f"CAGR {_chat_frac_pct(stt.get('cagr'))} · "
                f"샤프 {_chat_num(stt.get('sharpe'))} · "
                f"MDD {_chat_frac_pct(stt.get('mdd'))}")
            lines.append(
                f"- 승률 근거: 승리 {stt.get('승리 개월', 0)}/{stt.get('월 수', 0)}개월 "
                f"= {_chat_num(stt.get('월간 승률(%)'), 0)}% "
                "(버킷 수익률이 양수인 보유 기간 비율)")
            if not _chat_is_nan(stt.get("벤치마크 누적 수익률")):
                lines.append(
                    f"- 벤치마크 누적 {_chat_frac_pct(stt.get('벤치마크 누적 수익률'))} · "
                    f"초과 {_chat_num(stt.get('초과 누적(%p)'), 1, sign=True)}%p")
            if bt.get("holdings_last"):
                lines.append(f"- 마지막 리밸런싱 보유: {', '.join(bt['holdings_last'])}")
        lines.append("\n한계: 거래비용·세금·슬리피지 미반영, 현재 유니버스 기준이라 "
                     "생존 편향이 있고, 분배금 재투자는 가격 수익률에 반영되지 "
                     "않을 수 있습니다. 과거 성과가 미래 수익을 보장하지 않습니다. "
                     "리밸런싱 기록 전체는 데일리 탭 ETF 버킷 상세보기에서 CSV로 "
                     "받을 수 있어요.")
        return "\n".join(lines) + footer
    if intent == "regime":
        score = brief.get("regime_score")
        if score is None:
            return "레짐 점수를 계산하지 못했어요. 잠시 후 다시 조회해 주세요." + footer
        lines = [f"오늘 매크로 레짐은 **{_chat_num(score, 1)}점 — "
                 f"{brief.get('regime_label', '판단 불가')}**예요. "
                 "50이 중립, 높을수록 Risk-On, 낮을수록 Risk-Off입니다."]
        top = brief.get("regime_top") or []
        if top:
            lines.append("\n가장 크게 작용한 요인(기여도가 음수면 Risk-Off 쪽):")
            for lab, contrib, z in top:
                lines.append(f"- {lab}: 기여 {_chat_num(contrib, 2, sign=True)}, "
                             f"z-score {_chat_num(z, 2, sign=True)}")
        lines.append(f"\n레짐 팩터 {brief.get('regime_asof', '기준일 미상')} 기준이에요. "
                     "팩터 10개의 전체 기여도와 히스토리는 글로벌 비교 탭에서 "
                     "확인하세요.")
        return "\n".join(lines) + footer
    if intent == "market":
        idx = _chat_df(brief, "index_rows")
        if idx.empty:
            return "지수 데이터를 불러오지 못했어요. 잠시 후 다시 조회해 주세요." + footer
        lines = ["오늘 시장 한눈에요. 카드마다 기준일이 다를 수 있어요 "
                 "(미국 지수는 한국보다 하루 전 종가일 수 있음)."]
        for _, r in idx.iterrows():
            lines.append(f"- {r['자산']}: {_chat_num(r.get('현재값'))} "
                         f"({_chat_num(r.get('전일 대비(%)'), 2, sign=True)}%, "
                         f"{asof_label(r.get('기준일'))})")
        if brief.get("regime_score") is not None:
            lines.append(f"\n매크로 레짐은 {_chat_num(brief['regime_score'], 1)}점 — "
                         f"{brief.get('regime_label', '')}예요.")
        return "\n".join(lines) + footer
    if intent == "picks":
        buckets = brief.get("buckets") or {}
        if bucket and bucket in buckets:
            b = buckets[bucket]
            picks_b = b.get("picks")
            lines = [f"**{bucket} 버킷** — {b.get('rule', '')}"]
            if picks_b is None or picks_b.empty:
                lines.append("이 버킷의 추천 종목을 계산하지 못했어요.")
            else:
                lines += [_chat_pick_line(r, "버킷 점수")
                          for _, r in picks_b.iterrows()]
            return "\n".join(lines) + footer
        lines = ["오늘의 추천 종목 Top 10이에요. 점수 = 모멘텀(30) + 수급(30) + "
                 "밸류에이션(20) + 레짐 적합(20)입니다.",
                 brief.get("universe_basis") or universe_basis_caption()]
        for market, key in (("🇺🇸 미국", "picks_us"), ("🇰🇷 한국", "picks_kr")):
            dfp = _chat_df(brief, key)
            lines.append(f"\n**{market} 상위 {len(dfp)}개**")
            if dfp.empty:
                lines.append("- 추천 종목을 계산하지 못했어요.")
            else:
                lines += [_chat_pick_line(r) for _, r in dfp.iterrows()]
        lines.append("\n전략별로 보려면 \"상대강도 전략 추천 왜 뽑혔어?\"처럼 "
                     f"물어보세요. 전략은 {'·'.join(STRATEGY_NAMES)} "
                     f"{len(STRATEGY_NAMES)}개이고, 선정 horizon은 앞으로 "
                     "2주~1달입니다. 자세한 전략별 추천·백테스트는 추천종목 "
                     "탭에 있어요.")
        return "\n".join(lines) + footer
    if intent == "backtest":
        buckets = brief.get("buckets") or {}
        names = [bucket] if bucket in buckets else list(buckets)
        if not names:
            return "백테스트 데이터를 계산하지 못했어요." + footer
        lines = ["전략 백테스트 요약이에요. 같은 규칙으로 10년·2주 간격"
                 "(10거래일) 리밸런싱, 동일 비중 상위 5종목, 벤치마크는 "
                 "S&P500 50% + KOSPI 50%입니다. 선정 horizon은 앞으로 "
                 "2주~1달이에요."]
        for name in names:
            bt = (buckets.get(name) or {}).get("backtest")
            if bt is None:
                lines.append(f"\n**{name} 전략**: 아직 계산 안 했어요. "
                             "데일리 조회 속도를 위해 자동 계산하지 "
                             "않으니, 추천종목 탭의 '10년 백테스트 "
                             "불러오기' 버튼으로 계산해 주세요.")
                continue
            stt = bt.get("stats") or {}
            lines.append(
                f"\n**{name} 전략** ({bt.get('start', '—')} ~ {bt.get('end', '—')}, "
                f"보유 {bt.get('months', 0)}개 기간)")
            lines.append(
                f"- 누적 수익률 {_chat_frac_pct(stt.get('total_return'))} · "
                f"CAGR {_chat_frac_pct(stt.get('cagr'))} · "
                f"샤프 {_chat_num(stt.get('sharpe'))} · "
                f"MDD {_chat_frac_pct(stt.get('mdd'))}")
            lines.append(
                f"- 승률 근거: 승리 {stt.get('승리 기간', stt.get('승리 개월', 0))}/"
                f"{stt.get('기간 수', stt.get('월 수', 0))}개 기간 "
                f"= {_chat_num(stt.get('기간 승률(%)', stt.get('월간 승률(%)')), 0)}% "
                "(전략 수익률이 양수인 보유 기간 비율)")
            if not _chat_is_nan(stt.get("벤치마크 누적 수익률")):
                lines.append(
                    f"- 벤치마크 누적 {_chat_frac_pct(stt.get('벤치마크 누적 수익률'))} · "
                    f"초과 {_chat_num(stt.get('초과 누적(%p)'), 1, sign=True)}%p")
            _seg_map = {s["구간"]: s for s in (bt.get("segments") or [])}
            if "최근 3년" in _seg_map and "최근 3년 이전" in _seg_map:
                _r, _p = _seg_map["최근 3년"], _seg_map["최근 3년 이전"]
                lines.append(
                    f"- 구간별: 최근 3년 누적 {_r['누적 수익률(%)']:+.1f}%·"
                    f"승률 {_r['승률(%)']:.0f}%, 그 이전 누적 "
                    f"{_p['누적 수익률(%)']:+.1f}%·승률 {_p['승률(%)']:.0f}%")
            monthly = bt.get("monthly_detail")
            if monthly is not None and not monthly.empty and \
                    "버킷 수익률(%)" in monthly.columns:
                best = monthly.loc[monthly["버킷 수익률(%)"].idxmax()]
                worst = monthly.loc[monthly["버킷 수익률(%)"].idxmin()]
                lines.append(
                    f"- 가장 좋았던 기간 {best['보유 시작일']}~{best['보유 종료일']} "
                    f"{_chat_num(best['버킷 수익률(%)'], 1, sign=True)}%, "
                    f"가장 나빴던 기간 {worst['보유 시작일']}~{worst['보유 종료일']} "
                    f"{_chat_num(worst['버킷 수익률(%)'], 1, sign=True)}%")
            if bt.get("holdings_last"):
                lines.append(f"- 마지막 리밸런싱 보유: {', '.join(bt['holdings_last'])}")
        lines.append("\n한계: 거래비용·세금·슬리피지 미반영. "
                     + PIT_UNIVERSE_CAPTION
                     + " 과거 성과가 미래 수익을 보장하지 않습니다. "
                     "리밸런싱 기록 전체는 추천종목 탭 전략 상세보기에서 "
                     "CSV로 받을 수 있어요.")
        return "\n".join(lines) + footer
    if intent == "flow":
        if flow_row is not None:
            lines = [f"**{stock or '해당 종목'}** 외국인·기관 실수급이에요 "
                     "(네이버 금융 매매동향, 금액은 순매수 주식수 × 종가 추정)."]
            lines += _chat_flow_lines(flow_row)
            return "\n".join(lines) + footer
        check = _chat_df(brief, "kr_flow_check")
        if stock and not check.empty and "종목" in check.columns:
            hit = check[check["종목"] == stock]
            if not hit.empty:
                lines = [f"**{stock}** 외국인·기관 실수급이에요 "
                         "(네이버 금융 매매동향, 금액은 종가 기준 추정)."]
                lines += _chat_flow_lines(hit.iloc[0])
                return "\n".join(lines) + footer
        if stock:
            return (f"{stock}의 실수급 데이터를 아직 조회하지 못했어요. "
                    "미국 종목은 네이버 실수급이 없고, 한국 종목은 조회에 "
                    "실패했을 수 있어요. 글로벌 비교 탭의 투자자별 수급 "
                    "조회로 따로 확인해 주세요.") + footer
        if check.empty:
            return ("한국 추천 종목의 실수급을 조회하지 못했어요. "
                    "\"삼성전자 수급 어때?\"처럼 종목명을 넣어 물어보세요.") + footer
        lines = ["한국 추천 종목의 외국인·기관 실수급 교차확인이에요 "
                 "(최근 5거래일, 네이버 금융, 금액은 종가 기준 추정)."]
        for _, r in check.iterrows():
            lines.append(
                f"- **{r['종목']}**: {r.get('판정(최근5일)', '판정 불가')} · "
                f"외국인 {_chat_eok(r.get('외국인 5일 추정금액(억원)'))} · "
                f"기관 {_chat_eok(r.get('기관 5일 추정금액(억원)'))} "
                f"(기준일 {r.get('기준일', '—')})")
        return "\n".join(lines) + footer
    if intent == "stock" and stock:
        lines = [f"**{stock}**에 대해 대시보드 데이터에서 찾은 내용이에요."]
        found = False
        for key in ("picks_us", "picks_kr"):
            dfp = _chat_df(brief, key)
            if not dfp.empty and "종목" in dfp.columns:
                hit = dfp[dfp["종목"] == stock]
                if not hit.empty:
                    r = hit.iloc[0]
                    found = True
                    lines.append(f"\n오늘의 추천 Top 10에 들어 있어요 "
                                 f"(데일리 점수 {_chat_num(r.get('데일리 점수'), 1)}점, "
                                 f"1개월 {_chat_num(r.get('1개월(%)'), 1, sign=True)}%, "
                                 f"3개월 {_chat_num(r.get('3개월(%)'), 1, sign=True)}%).")
                    lines.append(_chat_pick_line(r))
        for bname, b in (brief.get("buckets") or {}).items():
            picks_b = (b or {}).get("picks")
            if picks_b is not None and not picks_b.empty and \
                    "종목" in picks_b.columns:
                hit = picks_b[picks_b["종목"] == stock]
                if not hit.empty:
                    found = True
                    lines.append(f"\n{bname} 버킷 추천에도 들어 있어요.")
                    lines.append(_chat_pick_line(hit.iloc[0], "버킷 점수"))
        for bname, b in (brief.get("etf_buckets") or {}).items():
            picks_e = (b or {}).get("picks")
            if picks_e is not None and not picks_e.empty and \
                    "ETF" in picks_e.columns:
                hit = picks_e[picks_e["ETF"] == stock]
                if not hit.empty:
                    found = True
                    r = hit.iloc[0]
                    lines.append(
                        f"\n연금 ETF {bname} 버킷 추천에 들어 있어요 "
                        f"({r.get('코드', '—')}, {r.get('자산군', '—')}, "
                        f"{_chat_num(r.get('버킷 점수'), 1)}점): "
                        f"{r.get('근거', '—')}")
        check = _chat_df(brief, "kr_flow_check")
        if flow_row is not None:
            found = True
            lines.append("\n외국인·기관 실수급(네이버 금융):")
            lines += _chat_flow_lines(flow_row)
        elif not check.empty and "종목" in check.columns:
            hit = check[check["종목"] == stock]
            if not hit.empty:
                found = True
                lines.append("\n외국인·기관 실수급(네이버 금융):")
                lines += _chat_flow_lines(hit.iloc[0])
        for key, label in (("movers_up", "급등"), ("movers_down", "급락")):
            mv = _chat_df(brief, key)
            if not mv.empty and "종목" in mv.columns:
                hit = mv[mv["종목"] == stock]
                if not hit.empty:
                    found = True
                    r = hit.iloc[0]
                    lines.append(f"\n오늘 유니버스 {label} 종목이에요: "
                                 f"{_chat_num(r.get('현재값'))} "
                                 f"({_chat_num(r.get('전일 대비(%)'), 2, sign=True)}%, "
                                 f"{asof_label(r.get('기준일'))}).")
        if not found:
            lines.append("\n오늘 추천·버킷·수급·급등락 데이터에는 이 종목이 없어요. "
                         "데일리 유니버스(국내·해외 시총 상위 각 100종목) 밖 종목이거나 "
                         "오늘 상위권에 들지 못한 경우예요. 기술적 분석 탭에서 "
                         "종목명을 넣어 직접 확인하거나, 아래 스냅샷으로 "
                         "덕칠이(Muse)에게 물어보세요.")
        return "\n".join(lines) + footer
    return ("그 질문은 대시보드 데이터만으로는 답할 수 없어요. 지어내지 않을게요. "
            f"예를 들어 {examples}처럼 물어보시거나, 아래 '덕칠이(Muse)에게 "
            "물어보기' 스냅샷을 Muse 채팅에 붙여넣어 주세요.") + footer

def chatbot_context_text(question, brief) -> str:
    """Muse 채팅(덕칠이)에 붙여넣을 스냅샷 텍스트. 현재 대시보드
    계산값과 사용자 질문을 묶어 맥락이 그대로 이어지게 한다."""
    lines = ["[PB 대시보드 스냅샷 — 덕칠이에게 질문]",
             "아래는 내 PB 투자 대시보드가 방금 계산한 실제 데이터야. "
             "이 스냅샷을 근거로 답해줘. 수치에는 출처와 기준일을 명시하고, "
             "스냅샷에 없는 내용은 모른다고 말해줘. 투자 자문이 아님을 전제로 해줘."]
    if not brief:
        lines.append("\n(아직 데일리 데이터를 조회하지 않은 상태)")
    else:
        lines.append(f"\n조회 시각: {brief.get('fetched_at', '—')} KST · "
                     f"지수 {brief.get('index_asof', '기준일 미상')} · "
                     f"레짐 팩터 {brief.get('regime_asof', '기준일 미상')} · "
                     f"추천 가격 {brief.get('picks_asof', '기준일 미상')}")
        lines.append(brief.get("universe_basis")
                     or universe_basis_caption())
        idx = _chat_df(brief, "index_rows")
        if not idx.empty:
            lines.append("\n## 주요 지수·매크로")
            for _, r in idx.iterrows():
                lines.append(f"- {r['자산']}: {_chat_num(r.get('현재값'))} "
                             f"({_chat_num(r.get('전일 대비(%)'), 2, sign=True)}%, "
                             f"{asof_label(r.get('기준일'))})")
        if brief.get("regime_score") is not None:
            lines.append(f"\n## 매크로 레짐\n- {_chat_num(brief['regime_score'], 1)}점 "
                         f"— {brief.get('regime_label', '')} (50 중립)")
            for lab, contrib, z in (brief.get("regime_top") or []):
                lines.append(f"- 주요 요인 {lab}: 기여 "
                             f"{_chat_num(contrib, 2, sign=True)}, z "
                             f"{_chat_num(z, 2, sign=True)}")
        for market, key in (("미국", "picks_us"), ("한국", "picks_kr")):
            dfp = _chat_df(brief, key)
            if not dfp.empty:
                lines.append(f"\n## 오늘의 추천 종목 ({market})")
                lines += [_chat_pick_line(r) for _, r in dfp.iterrows()]
        check = _chat_df(brief, "kr_flow_check")
        if not check.empty:
            lines.append("\n## 한국 추천 실수급 교차확인 (네이버 금융, 최근 5일 추정금액)")
            for _, r in check.iterrows():
                lines.append(
                    f"- {r['종목']}: {r.get('판정(최근5일)', '판정 불가')} · "
                    f"외국인 {_chat_eok(r.get('외국인 5일 추정금액(억원)'))} · "
                    f"기관 {_chat_eok(r.get('기관 5일 추정금액(억원)'))} · "
                    f"{r.get('교차확인', '')} (기준일 {r.get('기준일', '—')})")
        buckets = brief.get("buckets") or {}
        if buckets:
            lines.append("\n## 전략별 추천 + 백테스트 요약 "
                         f"(전략 {len(STRATEGY_NAMES)}개, horizon 앞으로 "
                         "2주~1달, 백테스트 10년·2주 간격 리밸런싱, "
                         "반월 시점 모집단, 생존 편향 완화)")
            for name, b in buckets.items():
                picks_b = (b or {}).get("picks")
                pick_names = (", ".join(picks_b["종목"].tolist())
                              if picks_b is not None and not picks_b.empty
                              and "종목" in picks_b.columns else "—")
                bt = (b or {}).get("backtest")
                if bt is None:
                    lines.append(f"- {name} 버킷 추천: {pick_names} · 백테스트 "
                                 "아직 계산 안 함(추천종목 탭에서 불러오기)")
                    continue
                stt = bt.get("stats") or {}
                lines.append(
                    f"- {name} 버킷 추천: {pick_names} · 백테스트 "
                    f"{bt.get('start', '—')}~{bt.get('end', '—')} 누적 "
                    f"{_chat_frac_pct(stt.get('total_return'))}, CAGR "
                    f"{_chat_frac_pct(stt.get('cagr'))}, 샤프 "
                    f"{_chat_num(stt.get('sharpe'))}, MDD "
                    f"{_chat_frac_pct(stt.get('mdd'))}, 승률 "
                    f"{stt.get('승리 기간', stt.get('승리 개월', 0))}/"
                    f"{stt.get('기간 수', stt.get('월 수', 0))}개 기간 "
                    "(거래비용·세금 미반영, 반월 시점 모집단)")
        etf_buckets = brief.get("etf_buckets") or {}
        if etf_buckets:
            lines.append("\n## 연금계좌용 국내상장 ETF 버킷 (주식 추천과 분리, "
                         "레버리지·인버스 제외)")
            lines.append(f"ETF 가격 {brief.get('etf_asof', '기준일 미상')} 기준 · "
                         f"백테스트 벤치마크 {PENSION_ETF_BENCHMARK_LABEL}")
            for name, b in etf_buckets.items():
                picks_e = (b or {}).get("picks")
                pick_txt = ("; ".join(
                    f"{r['ETF']}({r.get('코드', '—')}, {r.get('자산군', '—')}, "
                    f"{_chat_num(r.get('버킷 점수'), 1)}점)"
                    for _, r in picks_e.iterrows())
                    if picks_e is not None and not picks_e.empty
                    and "ETF" in picks_e.columns else "—")
                bt = (b or {}).get("backtest")
                if bt is None:
                    lines.append(f"- {name} 버킷 ETF 추천: {pick_txt} · 백테스트 계산 실패")
                    continue
                stt = bt.get("stats") or {}
                lines.append(
                    f"- {name} 버킷 ETF 추천: {pick_txt} · 백테스트 "
                    f"{bt.get('start', '—')}~{bt.get('end', '—')} 누적 "
                    f"{_chat_frac_pct(stt.get('total_return'))}, CAGR "
                    f"{_chat_frac_pct(stt.get('cagr'))}, 샤프 "
                    f"{_chat_num(stt.get('sharpe'))}, MDD "
                    f"{_chat_frac_pct(stt.get('mdd'))}, 승률 "
                    f"{stt.get('승리 개월', 0)}/{stt.get('월 수', 0)}개월 "
                    "(거래비용·세금 미반영, 생존 편향 있음)")
                if (b or {}).get("concentration"):
                    lines.append(f"  {b['concentration']}")
        if brief.get("failed"):
            lines.append(f"\n조회 실패로 제외된 항목: {', '.join(brief['failed'])}")
    lines.append(f"\n## 내 질문\n{str(question or '').strip() or '(질문을 적어주세요)'}")
    return "\n".join(lines)

# ============================================================
# 2-2. 배당 진단 — 순수 계산 + 캐시 조회 (탭5)
# ============================================================
def dividend_summary(divs, last_price, end_date=None, window_start=None):
    """배당 이력 -> TTM·지급 주기·완전한 연도 기준 성장/삭감 요약.

    연 배당 성장률은 부분 연도(조회 시작 해·올해)를 빼고 계산한다.
    예전에는 5년 창의 첫해·올해 합계를 그대로 비교해, 올해 지급이
    아직 안 끝났다는 이유만으로 성장률이 음수로 보이는 왜곡이 있었다.
    TTM 수익률은 최근 365일 실제 지급액 / 마지막 종가이며, 미래
    배당을 보장하는 값이 아니다(화면에 명시).
    """
    empty = {"ttm_amount": np.nan, "ttm_yield_pct": np.nan,
             "payments_ttm": 0, "frequency": "—", "annual": pd.Series(dtype=float),
             "complete_annual": pd.Series(dtype=float),
             "complete_cagr_pct": np.nan, "latest_complete_yoy_pct": np.nan,
             "growth_years": 0, "cut_years": 0, "last_amount": np.nan,
             "last_date": None}
    if divs is None:
        return empty
    try:
        s = pd.Series(divs, dtype=float)
        s.index = pd.to_datetime(s.index)
    except Exception:
        return empty
    s = s[np.isfinite(s.values)].sort_index()
    if s.empty:
        return empty
    end = pd.Timestamp(end_date) if end_date is not None else s.index[-1]
    if getattr(end, "tz", None) is not None:
        end = end.tz_localize(None)
    s = s[s.index <= end]
    if s.empty:
        return empty
    ttm = s[s.index > end - pd.Timedelta(days=365)]
    try:
        price = float(last_price)
    except (TypeError, ValueError):
        price = np.nan
    if len(s) > 1:
        median_days = pd.Series(s.index).diff().dt.days.dropna().abs().median()
        frequency = ("월배당" if median_days <= 35 else
                     "분기배당" if median_days <= 100 else
                     "반기배당" if median_days <= 200 else "연배당")
    else:
        frequency = "지급 1회"
    annual = s.groupby(s.index.year).sum()
    start = pd.Timestamp(window_start) if window_start is not None else s.index[0]
    if getattr(start, "tz", None) is not None:
        start = start.tz_localize(None)
    complete = annual[[y for y in annual.index
                       if pd.Timestamp(y, 1, 1) >= start.normalize()
                       and pd.Timestamp(y, 12, 31) <= end.normalize()]]
    cagr = np.nan
    if len(complete) >= 2 and complete.iloc[0] > 0 and complete.iloc[-1] > 0:
        span = int(complete.index[-1] - complete.index[0])
        if span >= 1:
            cagr = ((complete.iloc[-1] / complete.iloc[0]) ** (1 / span) - 1) * 100
    growth_years = cut_years = 0
    latest_yoy = np.nan
    for prev_y, cur_y in zip(complete.index[:-1], complete.index[1:]):
        if cur_y - prev_y != 1 or complete[prev_y] <= 0:
            continue
        yoy = (complete[cur_y] / complete[prev_y] - 1) * 100
        latest_yoy = yoy
        if yoy > 1:
            growth_years += 1
        elif yoy < -1:
            cut_years += 1
    return {"ttm_amount": float(ttm.sum()) if len(ttm) else 0.0,
            "ttm_yield_pct": (float(ttm.sum()) / price * 100
                              if price and np.isfinite(price) and price > 0 else np.nan),
            "payments_ttm": int(len(ttm)), "frequency": frequency,
            "annual": annual, "complete_annual": complete,
            "complete_cagr_pct": cagr, "latest_complete_yoy_pct": latest_yoy,
            "growth_years": growth_years, "cut_years": cut_years,
            "last_amount": float(s.iloc[-1]), "last_date": s.index[-1]}


def dividend_spread_text(summary, benchmark_label, benchmark_pct):
    """TTM 배당수익률과 국채금리의 차이 문장. 금리가 없으면 비교 불가."""
    y = (summary or {}).get("ttm_yield_pct", np.nan)
    if y is None or not np.isfinite(y):
        return "TTM 배당수익률을 계산할 수 없어 국채금리와 비교할 수 없습니다."
    if benchmark_pct is None or not np.isfinite(benchmark_pct):
        return (f"TTM 배당수익률은 {y:.2f}%입니다. {benchmark_label} 조회가 "
                "안 돼 금리 대비 스프레드는 표시하지 않습니다.")
    spread = y - float(benchmark_pct)
    direction = "높습니다" if spread >= 0 else "낮습니다"
    text = (f"TTM 배당수익률 {y:.2f}%는 {benchmark_label} "
            f"{float(benchmark_pct):.2f}%보다 {abs(spread):.2f}%p {direction}. "
            "배당은 확정 이자가 아니며 삭감될 수 있어, 스프레드만으로 "
            "채권보다 유리하다고 볼 수 없습니다.")
    cuts = (summary or {}).get("cut_years", 0)
    if cuts:
        text += f" 완전한 연도 기준 배당 삭감이 {cuts}회 있었습니다."
    return text


@st.cache_data(ttl=21600, show_spinner=False)
def fetch_dividend_history(ticker_yf, start_date_str):
    """탭5 주가·배당 이력 (6시간 캐시).

    Streamlit은 탭을 열지 않아도 모든 탭 코드를 실행하므로, 예전처럼
    캐시 없이 5년치 주가와 배당을 매 실행마다 다시 받으면 다른 탭을
    조작할 때도 이 조회가 반복됐다. 주가 조회 실패는 예외로 올려
    캐시에 남기지 않는다(일시 실패가 6시간 굳는 것 방지).
    """
    if yf is None:
        raise RuntimeError("yfinance를 불러오지 못했습니다.")
    tk = yf.Ticker(ticker_yf)
    df_price = yf.download(ticker_yf, start=start_date_str, progress=False,
                           auto_adjust=False)
    if df_price is not None and isinstance(df_price.columns, pd.MultiIndex):
        df_price.columns = df_price.columns.get_level_values(0)
    if df_price is None or df_price.empty or "Close" not in df_price.columns:
        raise RuntimeError("주가 데이터를 불러오지 못했습니다.")
    if getattr(df_price.index, "tz", None) is not None:
        df_price.index = df_price.index.tz_localize(None)
    divs = tk.dividends
    if divs is None or len(divs) == 0 or not isinstance(divs.index, pd.DatetimeIndex):
        try:
            divs = pd.Series(divs, dtype=float)
            divs.index = pd.to_datetime(divs.index)
        except Exception:
            divs = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    if getattr(divs.index, "tz", None) is not None:
        divs.index = divs.index.tz_localize(None)
    return df_price, divs

def render_bucket_backtest(bname, bt, benchmark_label, key_prefix,
                           limits_text, bt_state="failed"):
    """전략 백테스트 요약+차트+상세보기 렌더링 (주식 전략·연금 ETF 공용).

    리밸런싱 주기 표기는 bt의 rebalance_label/period_label을 따른다
    (주식 전략 2주 간격, 연금 ETF 월말). 벤치마크 라벨과 한계 문구는
    호출 측이 정한다. bt가 없을 때는 bt_state로 계산 전(not_run)과
    실패(failed)를 구분해 표시한다."""
    if bt is None:
        if bt_state == "not_run":
            st.caption(f"백테스트: {backtest_state_label('not_run')}입니다. "
                       "데일리 조회 속도를 위해 자동 계산하지 않으니, "
                       "추천종목 탭 상단의 '10년 백테스트 불러오기' "
                       "버튼으로 계산해 주세요 (최대 6시간 캐시).")
        else:
            st.caption(f"백테스트: {backtest_state_label('failed')}입니다. "
                       "데이터 조회 실패일 수 있으니 잠시 후 다시 "
                       "시도해 주세요.")
        return
    _plabel = bt.get("period_label", "월")
    st.markdown(f"**백테스트 — 같은 규칙, {bt.get('rebalance_label', '월말 리밸런싱')}, "
                "동일 비중 상위 5개 "
                f"(벤치마크: {benchmark_label}, 일별 50/50 수익률 복리·"
                "가격지수라 배당·환율 미반영) "
                f"· 기간 {bt['start']} ~ {bt['end']} "
                f"· 보유 {bt['months']}개 기간 · 거래비용·세금·슬리피지 미반영 · "
                + ("반월 시점 모집단(월중·월말 시총 상위 국내100+해외100)**"
                   if bt.get("pit_universe") else "현재 유니버스 기준(생존 편향 있음)**"))
    stt = bt["stats"]
    metric_row([
        ("누적 수익률", pct(stt.get("total_return"))),
        ("연환산 수익률(CAGR)", pct(stt.get("cagr"))),
        ("변동성(연)", pct(stt.get("vol"))),
        ("샤프 지수", f"{stt.get('sharpe', np.nan):.2f}"
         if not np.isnan(stt.get("sharpe", np.nan)) else "—"),
        ("최대 낙폭(MDD)", pct(stt.get("mdd"))),
        (f"{_plabel} 승률({stt.get('기간 수', stt.get('월 수', 0))}개 기간)",
         f"{stt.get('기간 승률(%)', stt.get('월간 승률(%)', np.nan)):.0f}%"
         if not np.isnan(stt.get("기간 승률(%)",
                                 stt.get("월간 승률(%)", np.nan))) else "—"),
    ], per_row=3)
    _cov = bt.get("coverage") or {}
    if _cov.get("eligible_first") is not None:
        st.caption(f"선정 가능 종목(종가 65거래일 이상): 첫 리밸런싱 "
                   f"{_cov['eligible_first']}개 → 마지막 {_cov.get('eligible_last', '—')}개 "
                   f"(유니버스 {_cov.get('universe_n', '—')}개 중). 당시 상장 전이거나 "
                   "상장 직후인 종목은 그 구간 선정에서 제외됩니다.")
    _segs = [s for s in (bt.get("segments") or [])
             if s["구간"] in ("전체 기간", "최근 3년", "최근 3년 이전",
                              "전반 절반", "후반 절반")]
    if len(_segs) >= 3 and (bt.get("years") or 0) >= 5:
        st.markdown("**구간별 성과** — 특정 구간에만 통한 전략인지 나눠 본 값입니다.")
        st.dataframe(pd.DataFrame(_segs), width="stretch", hide_index=True)
        st.caption("구간 누적은 보유 기간 수익률의 복리, 승률은 전략 수익률이 "
                   "양수인 기간 비율입니다. 전체 기간 누적은 위 요약과 같은 값입니다.")
    eq = bt["equity"]
    fig_bt = go.Figure()
    fig_bt.add_trace(go.Scatter(x=eq.index, y=eq.values, name=f"{bname} 버킷",
                                line=dict(color=NAVY, width=2)))
    if bt.get("benchmark_equity") is not None:
        be = bt["benchmark_equity"]
        fig_bt.add_trace(go.Scatter(
            x=be.index, y=be.values, name=f"벤치마크({benchmark_label})",
            line=dict(color=GOLD, width=2, dash="dash")))
    fig_bt.update_layout(yaxis_title="누적 가치 (시작=100)")
    _bt_log_ok = log_scale_eligible(eq.values) and (
        bt.get("benchmark_equity") is None
        or log_scale_eligible(bt["benchmark_equity"].values))
    if log_toggle(f"{key_prefix}_log", disabled=not _bt_log_ok) and _bt_log_ok:
        apply_log_scale(fig_bt)
    st.plotly_chart(style_fig(
        fig_bt, height=380,
        title=f"{bname} 버킷 백테스트 — 누적 수익률 vs 벤치마크"),
        width="stretch")
    st.caption(f"마지막 리밸런싱 보유: {', '.join(bt.get('holdings_last', [])) or '—'}")
    st.caption("백테스트 결과는 최대 6시간 캐시됩니다"
               + (f" (계산 {bt['computed_at']} KST)" if bt.get("computed_at") else "")
               + ". 오늘의 추천은 1시간 캐시로 따로 갱신됩니다.")
    _detail = bt.get("detail")
    _monthly = bt.get("monthly_detail")
    with st.expander(f"🔍 {bname} 전략 백테스트 상세보기 — "
                     "리밸런싱 기록·기간별 수익률·계산 근거"):
        st.markdown("**규칙·점수 산식**")
        st.markdown(BUCKET_RULE_DETAIL.get(bname, ""))
        _uni = bt.get("universe") or []
        _method = (f"**방법** — {bt.get('rebalance_label', '월말 리밸런싱')}으로, "
                   "각 리밸런싱일에 그날까지의 데이터만으로 "
                   + (f"유니버스 {len(_uni)}개의 " if _uni else "유니버스의 ")
                   + f"점수를 계산해 상위 {bt.get('n_holdings', 5)}개를 "
                     "동일 비중으로 다음 리밸런싱일까지 보유합니다. ")
        if bt.get("first_rebalance"):
            _method += f"첫 리밸런싱 {bt['first_rebalance']}, "
        _method += (f"보유 기간 {bt['months']}개, 데이터 기준일 "
                    f"{bt['end']} 종가까지. 결측일이 있으면 그날은 보유 "
                    "종목끼리 비중을 다시 나눕니다. 상장 기간이 짧은 ETF는 "
                    "데이터가 쌓이기 전 구간에서 점수가 0이라 선정되지 "
                    "않을 수 있습니다.")
        st.markdown(_method)
        if bname == "시황" and not bt.get("regime_applied", True):
            st.caption("⚠️ 과거 레짐 점수를 계산하지 못해 이번 백테스트는 "
                       "레짐 적합을 중립으로 두고 계산했습니다.")
        if _uni:
            st.markdown("**유니버스** — " + ", ".join(_uni))
        st.markdown(f"**한계** — {limits_text}")
        if _monthly is None or _monthly.empty:
            st.caption("상세 기록이 없는 이전 계산 결과라 월별 표·"
                       "리밸런싱 기록은 표시할 수 없습니다. "
                       "위 요약 지표는 기존 계산 결과입니다.")
        if _monthly is not None and not _monthly.empty:
            st.markdown(f"**보유 기간별 수익률** — 승률 "
                        f"{stt.get('승리 기간', stt.get('승리 개월', 0))}/"
                        f"{stt.get('기간 수', stt.get('월 수', 0))}개 기간 "
                        f"= {stt.get('기간 승률(%)', stt.get('월간 승률(%)', np.nan)):.0f}% "
                        "(전략 수익률이 양수인 기간 비율)")
            st.dataframe(_monthly, width="stretch", hide_index=True)
            download_csv(_monthly, f"📥 {bname} 전략 기간별 수익률 CSV",
                         f"{key_prefix}_monthly.csv")
        if _detail is not None and not _detail.empty:
            st.markdown("**리밸런싱 기록** — 종목별 기여도를 더하면 그 기간 "
                        "포트폴리오 수익률과 일치합니다.")
            _reb_dates = list(dict.fromkeys(_detail["리밸런싱일"]))
            _sel = st.selectbox("리밸런싱 날짜 선택 (전체는 아래 표·CSV)",
                                ["전체"] + _reb_dates[::-1],
                                key=f"{key_prefix}_detail_date")
            _show = _detail if _sel == "전체" else \
                _detail[_detail["리밸런싱일"] == _sel]
            st.dataframe(_show, width="stretch", hide_index=True)
            download_csv(_detail, f"📥 {bname} 전략 리밸런싱 기록 CSV",
                         f"{key_prefix}_detail.csv")

# ============================================================
# 3. 탭 구성
# ============================================================
tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8, tab9, tab_picks, tab10 = st.tabs([
    "기술적 분석", "글로벌 비교", "섹터 밸류에이션", "포트폴리오",
    "배당 트래커", "퀀트 스크리너", "파생 관제", "ETF 왝더독", "📅 데일리",
    "🎯 추천종목", "🤖 덕칠이 챗봇",
])

# ---------------- [탭 1] 기술적 분석 ----------------
with tab1:
    c1, c2 = st.columns([1, 4])
    with c1:
        st.subheader("종목 · 지표")
        target_t1 = st.text_input("분석할 종목/티커", "NVDA", key="t1")
        chart_type = st.radio("차트 형식", ["봉형식 (Candle)", "선형식 (Line)"], index=0)
        # 기본 3년(1095일): 5년치(1825일)보다 다운로드가 가볍고, 길게 보고 싶으면 슬라이더로 늘릴 수 있다
        p_t1 = st.slider("조회 기간(일)", 30, 3650, 1095, step=30, key="t1_slider")
        s_t1 = pd.Timestamp.now() - pd.Timedelta(days=p_t1)
        st.markdown("---")
        sh_ma = st.checkbox("이동평균선 (MA)", value=True, key="t1_ma")
        ma_list = [
            st.number_input("단기 MA", 1, 100, 20, key="t1_ma1"),
            st.number_input("중기 MA", 1, 200, 60, key="t1_ma2"),
            st.number_input("장기 MA", 1, 300, 120, key="t1_ma3"),
        ]
        sh_bb = st.checkbox("볼린저 밴드", key="t1_bb")
        sh_vol = st.checkbox("거래량", value=True, key="t1_vol")
        sh_macd = st.checkbox("MACD", True, key="t1_macd")
        sh_rsi = st.checkbox("RSI", True, key="t1_rsi")
    with c2:
        df_raw = fetch_data(target_t1, s_t1)
        if df_raw is None or df_raw.empty:
            st.warning("데이터를 불러오지 못했습니다. 티커를 확인해 주세요.")
        else:
            df = resample_ohlcv(df_raw.copy(), resample_freq)
            for m in ma_list:
                df[f"MA{m}"] = df["Close"].rolling(m).mean()
            if sh_bb:
                mb = df["Close"].rolling(20).mean(); std = df["Close"].rolling(20).std()
                df["UB"] = mb + std * 2; df["LB"] = mb - std * 2; df["MB"] = mb
            if sh_macd:
                e1 = df["Close"].ewm(span=12).mean(); e2 = df["Close"].ewm(span=26).mean()
                df["M"] = e1 - e2; df["S"] = df["M"].ewm(span=9).mean(); df["H"] = df["M"] - df["S"]
            if sh_rsi:
                d = df["Close"].diff(); u = d.clip(lower=0); dn = -d.clip(upper=0)
                au = u.ewm(com=13).mean(); ad = dn.ewm(com=13).mean()
                df["RSI"] = 100 - (100 / (1 + au / ad))

            # --- KPI 카드 (신규) ---
            stats = perf_stats(df_raw["Close"])
            if stats:
                pos = (stats["last"] - stats["low_52w_proxy"]) / max(stats["high_52w_proxy"] - stats["low_52w_proxy"], 1e-9)
                metric_row([
                    ("현재가", f"{stats['last']:,.2f}"),
                    ("기간 수익률", pct(stats["total_return"])),
                    ("연환산 변동성", pct(stats["vol"], 1).replace("+", "")),
                    ("샤프 지수", f"{stats['sharpe']:.2f}" if not np.isnan(stats["sharpe"]) else "—"),
                    ("최대 낙폭 (MDD)", pct(stats["mdd"])),
                    ("최근 1년 범위 내 위치", f"{pos*100:.0f}%"),
                ], per_row=3)
                st.caption(f"{target_t1} {asof_label(df_raw.index[-1])} · 조회 {now_kst_str()} KST"
                           " · 실시간 아님 (전일 종가/당일 값)")

            # --- 자동 신호 요약 (신규) ---
            signals = []
            last = df.iloc[-1]
            if sh_ma and all(f"MA{m}" in df.columns for m in ma_list):
                if last["Close"] > last[f"MA{ma_list[0]}"] > last[f"MA{ma_list[1]}"] > last[f"MA{ma_list[2]}"]:
                    signals.append("이동평균 정배열 — 상승 추세 유지")
                elif last["Close"] < last[f"MA{ma_list[0]}"] < last[f"MA{ma_list[1]}"] < last[f"MA{ma_list[2]}"]:
                    signals.append("이동평균 역배열 — 하락 추세 주의")
                else:
                    signals.append("이동평균 혼조 — 방향성 약함")
            if sh_rsi and "RSI" in df.columns and not np.isnan(last["RSI"]):
                r = last["RSI"]
                signals.append(f"RSI {r:.0f} — " + ("과매수 구간" if r >= 70 else "과매도 구간" if r <= 30 else "중립 구간"))
            if sh_macd and "H" in df.columns:
                signals.append("MACD 히스토그램 양전환 구간" if last["H"] > 0 else "MACD 히스토그램 음전환 구간")
            if signals:
                st.markdown(f'<div class="insight"><b>오늘의 신호 요약 · {target_t1}</b> '
                            f'<span style="color:#5B6472;font-size:12px">({asof_label(df.index[-1])})</span><br>'
                            + " &nbsp;|&nbsp; ".join(signals) + "</div>", unsafe_allow_html=True)
                st.markdown("")

            rows = 1 + int(sh_vol and "Volume" in df.columns) + int(sh_macd) + int(sh_rsi)
            hts = [0.58] + [0.14] * (rows - 1) if rows > 1 else [1.0]
            fig = make_subplots(rows=rows, cols=1, shared_xaxes=True, vertical_spacing=0.04, row_heights=hts)
            if chart_type == "봉형식 (Candle)" and "Open" in df.columns:
                fig.add_trace(go.Candlestick(
                    x=df.index, open=df["Open"], high=df["High"], low=df["Low"], close=df["Close"],
                    name="가격", increasing_line_color=UP, decreasing_line_color=DOWN,
                    increasing_fillcolor=UP, decreasing_fillcolor=DOWN), 1, 1)
            else:
                fig.add_trace(go.Scatter(x=df.index, y=df["Close"], mode="lines", name="종가",
                                         line=dict(color=NAVY, width=2)), 1, 1)
            if sh_ma:
                for m, col in zip(ma_list, [GOLD, TEAL, "#7A8BA6"]):
                    fig.add_trace(go.Scatter(x=df.index, y=df[f"MA{m}"], name=f"MA{m}",
                                             line=dict(color=col, width=1.4)), 1, 1)
            if sh_bb:
                fig.add_trace(go.Scatter(x=df.index, y=df["UB"], name="BB 상단", line=dict(dash="dot", color="#B9BEC7")), 1, 1)
                fig.add_trace(go.Scatter(x=df.index, y=df["LB"], name="BB 하단", line=dict(dash="dot", color="#B9BEC7"),
                                         fill="tonexty", fillcolor="rgba(15,32,67,0.05)"), 1, 1)
            curr = 2
            if sh_vol and "Volume" in df.columns:
                colors = np.where(df["Close"] >= df["Open"] if "Open" in df.columns else df["Close"].diff() >= 0, UP, DOWN)
                fig.add_trace(go.Bar(x=df.index, y=df["Volume"], name="거래량", marker_color=colors, opacity=0.55), curr, 1); curr += 1
            if sh_macd:
                fig.add_trace(go.Scatter(x=df.index, y=df["M"], name="MACD", line=dict(color=NAVY)), curr, 1)
                fig.add_trace(go.Scatter(x=df.index, y=df["S"], name="Signal", line=dict(color=GOLD)), curr, 1)
                fig.add_trace(go.Bar(x=df.index, y=df["H"], name="Hist",
                                     marker_color=np.where(df["H"] >= 0, UP, DOWN), opacity=0.5), curr, 1); curr += 1
            if sh_rsi:
                fig.add_trace(go.Scatter(x=df.index, y=df["RSI"], name="RSI", line=dict(color=TEAL)), curr, 1)
                fig.add_hline(y=70, line_dash="dash", line_color=UP, row=curr, col=1)
                fig.add_hline(y=30, line_dash="dash", line_color=DOWN, row=curr, col=1)
            _t1_log_ok = log_scale_eligible(df["Close"])
            if log_toggle("t1_price_log", "📐 가격 차트 로그 스케일 (Y축)",
                          disabled=not _t1_log_ok) and _t1_log_ok:
                apply_log_scale(fig, rows=[1])
            fig.update_layout(xaxis_rangeslider_visible=False)
            st.plotly_chart(style_fig(fig, height=820, title=f"{target_t1} · {freq_option}"), width="stretch")
            st.caption("로그 토글은 가격 패널에만 적용됩니다. 거래량·MACD(음수 가능)·RSI(0~100)는 선형 축을 유지합니다."
                       + ("" if _t1_log_ok else " 지금 가격은 음수·0이 섞여 로그 축을 쓸 수 없습니다."))

            # --- 수급 프록시 패널 (신규) ---
            st.markdown("#### 수급 프록시 패널")
            st.markdown('<p class="section-note">실제 투자자별 수급이 아니라 가격·거래량에서 추정한 프록시입니다. '
                        'OBV는 거래량 방향 누적, MFI는 거래량 가중 RSI, CMF는 종가 위치 기반 자금 흐름, '
                        'RVOL은 20일 평균 대비 거래량 배수, VWAP 괴리는 20일 거래량가중 평균가 대비 위치입니다.</p>',
                        unsafe_allow_html=True)
            flow_summary, flow_df = flow_indicators(df_raw)
            if not flow_summary:
                st.info("거래량 데이터가 없어 수급 프록시를 계산할 수 없습니다. (지수·매크로 지표는 거래량이 없습니다)")
            else:
                def _fmt(v, fmt="{:.2f}"):
                    return "—" if v is None or (isinstance(v, float) and np.isnan(v)) else fmt.format(v)
                metric_row([
                    ("OBV 20일 변화", _fmt(flow_summary["OBV_20일변화(평균거래량배)"], "{:+.1f}배")),
                    ("MFI (14일)", _fmt(flow_summary["MFI14"], "{:.0f}")),
                    ("CMF (20일)", _fmt(flow_summary["CMF20"], "{:+.3f}")),
                    ("거래량 급증률 RVOL", _fmt(flow_summary["RVOL"], "{:.2f}배")),
                    ("VWAP 괴리율", _fmt(flow_summary["VWAP괴리(%)"], "{:+.2f}%")),
                ], per_row=3)
                st.caption(f"수급 프록시 {asof_label(df_raw.index[-1])} · 가격·거래량 기반 추정")
                flow_tail = flow_df.tail(250)
                ff = make_subplots(rows=2, cols=1, shared_xaxes=True,
                                   row_heights=[0.55, 0.45], vertical_spacing=0.08)
                obv_norm = flow_tail["OBV"] / flow_tail["OBV"].abs().max() * 100 if flow_tail["OBV"].abs().max() else flow_tail["OBV"]
                ff.add_trace(go.Scatter(x=flow_tail.index, y=obv_norm, name="OBV (정규화)",
                                        line=dict(color=TEAL, width=1.8)), 1, 1)
                ff.add_trace(go.Scatter(x=flow_tail.index, y=flow_tail["MFI14"], name="MFI14",
                                        line=dict(color=NAVY, width=1.6)), 2, 1)
                ff.add_trace(go.Scatter(x=flow_tail.index, y=flow_tail["CMF20"] * 100, name="CMF20 ×100",
                                        line=dict(color=GOLD, width=1.6)), 2, 1)
                ff.add_hline(y=80, line_dash="dash", line_color=UP, row=2, col=1)
                ff.add_hline(y=20, line_dash="dash", line_color=DOWN, row=2, col=1)
                ff.add_hline(y=0, line_color="#B9BEC7", row=2, col=1)
                st.plotly_chart(style_fig(ff, height=460, title=f"{target_t1} 수급 프록시 (최근 250일)"), width="stretch")
                st.caption("OBV 정규화·CMF는 음수가 될 수 있고 MFI는 0~100 범위라 이 차트에는 로그 축을 적용하지 않습니다.")
            # --- 한국 종목 외국인·기관 실수급 (네이버, 프록시와 대조) ---
            # 탭2 프리셋·데일리에서만 보이던 실데이터를 종목 단위 기술적
            # 분석에서도 바로 확인할 수 있게 한다. 버튼 뒤에서만 조회해
            # 첫 로딩 속도는 그대로 둔다.
            st.markdown("#### 외국인·기관 실수급 (한국 종목)")
            st.markdown('<p class="section-note">위 프록시와 달리 네이버 금융이 집계한 '
                        '외국인·기관·개인 순매수 실데이터입니다(최근 10거래일). '
                        '금액은 순매수 주식수 × 그날 종가로 추정한 값이라 실제 '
                        '체결금액과 다를 수 있습니다.</p>',
                        unsafe_allow_html=True)
            if not kr_stock_code(target_t1):
                st.caption("한국 종목(한글 종목명·6자리 코드·.KS/.KQ)을 입력하면 "
                           "외국인·기관 실수급을 조회할 수 있습니다. "
                           "미국 종목은 해당 데이터가 없어 프록시만 표시됩니다.")
            elif st.button("외국인·기관 실수급 조회 (네이버 금융)",
                           key="t1_investor_run"):
                with st.spinner("네이버 금융 투자자별 매매동향 조회 중..."):
                    _inv_summary, _inv_daily = \
                        fetch_naver_investor_detail(target_t1)
                st.session_state["t1_investor_result"] = (
                    target_t1, _inv_summary, _inv_daily, now_kst_str())
            _inv_saved = st.session_state.get("t1_investor_result")
            if kr_stock_code(target_t1) and _inv_saved and \
                    _inv_saved[0] == target_t1:
                _, _inv_summary, _inv_daily, _inv_at = _inv_saved
                if _inv_summary is None or _inv_daily.empty:
                    st.warning("투자자별 실수급을 조회하지 못했습니다. "
                               "잠시 뒤 다시 눌러 보세요. (프록시 값으로 "
                               "대신 채우지 않습니다)")
                else:
                    def _eok(v):
                        return ("—" if v is None or pd.isna(v)
                                else f"{v:+,.0f}억원")
                    metric_row([
                        ("외국인 5일 추정금액",
                         _eok(_inv_summary.get("외국인 5일 추정금액(억원)"))),
                        ("기관 5일 추정금액",
                         _eok(_inv_summary.get("기관 5일 추정금액(억원)"))),
                        ("개인 5일 추정금액",
                         _eok(_inv_summary.get("개인 5일 추정금액(억원)"))),
                        ("판정 (최근 5일)",
                         str(_inv_summary.get("판정(최근5일)", "판정 불가"))),
                        ("외국인 연속",
                         str(_inv_summary.get("외국인 연속", "—"))),
                        ("외국인보유율",
                         "—" if pd.isna(_inv_summary.get("외국인보유율(%)"))
                         else f"{_inv_summary['외국인보유율(%)']:.2f}%"),
                    ], per_row=3)
                    _proxy_score, _, _ = flow_proxy_score(flow_summary)
                    st.markdown(
                        '<div class="insight"><b>프록시 vs 실수급</b> — '
                        + flow_proxy_real_alignment(_proxy_score, _inv_summary)
                        + "</div>", unsafe_allow_html=True)
                    _fig_inv = make_subplots(specs=[[{"secondary_y": True}]])
                    _fig_inv.add_trace(go.Bar(
                        x=_inv_daily["날짜"],
                        y=_inv_daily["외국인 추정금액(억원)"],
                        name="외국인 추정금액", marker_color=TEAL), secondary_y=False)
                    _fig_inv.add_trace(go.Bar(
                        x=_inv_daily["날짜"],
                        y=_inv_daily["기관 추정금액(억원)"],
                        name="기관 추정금액", marker_color=GOLD), secondary_y=False)
                    _fig_inv.add_trace(go.Scatter(
                        x=_inv_daily["날짜"],
                        y=_inv_daily["외국인+기관 누적(억원)"],
                        name="외국인+기관 누적 (조회 구간)",
                        line=dict(color=NAVY, width=2.2)), secondary_y=True)
                    _fig_inv.add_hline(y=0, line_color="#B9BEC7")
                    _fig_inv.update_yaxes(title_text="일자별 추정금액 (억원)",
                                          secondary_y=False)
                    _fig_inv.update_yaxes(title_text="누적 추정금액 (억원)",
                                          secondary_y=True, showgrid=False)
                    _fig_inv.update_layout(barmode="group")
                    st.plotly_chart(style_fig(
                        _fig_inv, height=440,
                        title=f"{target_t1} 외국인·기관 일자별 실수급 (최근 {len(_inv_daily)}거래일)"),
                        width="stretch")
                    st.caption("순매수·순매도가 섞여 음수가 되므로 이 차트에는 "
                               "로그 축을 적용하지 않습니다. 누적선은 조회 "
                               "구간 시작을 0으로 둔 값입니다.")
                    _inv_show = _inv_daily.sort_values(
                        "날짜", ascending=False).copy()
                    _inv_show["날짜"] = _inv_show["날짜"].dt.strftime("%Y-%m-%d")
                    st.dataframe(_inv_show.round(1), width="stretch",
                                 hide_index=True)
                    download_csv(_inv_show, "📥 외국인·기관 실수급 CSV",
                                 f"{target_t1}_investor_flow.csv")
                st.caption(f"기준일 {_inv_summary.get('기준일', '—') if _inv_summary else '—'}"
                           f" · 조회 시각 {_inv_at} KST · 출처: 네이버 금융 "
                           "투자자별 매매동향 (금액은 종가 기준 추정)")
            download_csv(df, "📥 분석 데이터 CSV 다운로드", f"{target_t1}_analysis.csv")

# ---------------- [탭 2] 글로벌 비교 ----------------
with tab2:
    # --- 매크로 레짐 관제 (신규) ---
    st.markdown("### 매크로 레짐 관제 — 지금은 Risk-On인가, Risk-Off인가")
    st.markdown('<p class="section-note">VIX·달러·금리·신용스프레드·원자재·환율·반도체 지수를 최근 1년 분포에서 '
                '어디에 있는지(z-score)로 바꿔 하나의 점수로 합칩니다. 50이 중립, 높을수록 위험 선호, 낮을수록 위험 회피입니다.</p>',
                unsafe_allow_html=True)
    if st.checkbox("레짐 점수 불러오기", value=True, key="t2_regime_on"):
        with st.spinner("매크로 지표 조회 중... (병렬 조회)"):
            # 730일이면 252일 윈도우 + 히스토리를 그리기에 충분하고,
            # 3년치(1095일)보다 다운로드가 가볍다.
            regime_start = pd.Timestamp.now() - pd.Timedelta(days=730)
            factor_series = {}
            # 구리/금 비율용으로 구리도 함께 받는다. 예전 코드는 구리를
            # 루프에서 건너뛰고 뒤에서 한 번 더 조회해 중복 호출이 있었다.
            fetch_keys = [mk for _, mk, _, _ in REGIME_FACTORS if mk != "구리/금"] + ["구리 선물 (Copper)"]
            with ThreadPoolExecutor(max_workers=8) as ex:
                futs = {ex.submit(fetch_data, mk, regime_start): mk for mk in fetch_keys}
                series_by_key = {}
                for fut in as_completed(futs):
                    try:
                        d = fut.result()
                    except Exception:
                        d = None
                    if d is not None and not d.empty:
                        series_by_key[futs[fut]] = d["Close"]
            for label, macro_key, sign, weight in REGIME_FACTORS:
                if macro_key == "구리/금":
                    continue
                if macro_key in series_by_key:
                    factor_series[label] = (series_by_key[macro_key], sign, weight)
            copper, gold = series_by_key.get("구리 선물 (Copper)"), series_by_key.get("금 선물 (Gold)")
            if copper is not None and gold is not None:
                ratio = (copper / gold).dropna()
                if len(ratio) >= 20:
                    factor_series["구리선물/금선물 비율"] = (ratio, +1, 0.9)
            regime_score, regime_detail = compute_regime_score(factor_series)
        if regime_score is None:
            st.warning("매크로 지표를 불러오지 못해 레짐 점수를 계산할 수 없습니다. 잠시 후 다시 시도해 주세요.")
        else:
            rc1, rc2 = st.columns([1, 2])
            with rc1:
                gauge = go.Figure(go.Indicator(
                    mode="gauge+number", value=round(regime_score, 1),
                    title={"text": f"레짐 점수<br>{regime_label(regime_score)}"},
                    gauge={"axis": {"range": [0, 100]}, "bar": {"color": NAVY},
                           "steps": [{"range": [0, 35], "color": "#DCE6F2"},
                                     {"range": [35, 65], "color": "#EDEFF3"},
                                     {"range": [65, 100], "color": "#F2DCDC"}]}))
                st.plotly_chart(style_fig(gauge, height=300), width="stretch")
            with rc2:
                if not regime_detail.empty:
                    contrib_sorted = regime_detail.sort_values("기여도")
                    fb2 = go.Figure(go.Bar(
                        x=contrib_sorted["기여도"], y=contrib_sorted["지표"], orientation="h",
                        marker_color=np.where(contrib_sorted["기여도"] >= 0, UP, DOWN)))
                    fb2.add_vline(x=0, line_color="#5B6472")
                    st.plotly_chart(style_fig(fb2, height=340, title="팩터별 기여도 (오른쪽=Risk-On 쪽)"), width="stretch")
            st.caption("레짐 게이지는 0~100 고정 범위, 팩터 기여도는 음수·양수가 섞여 있어 두 차트 모두 로그 축을 적용하지 않습니다.")
            if not regime_detail.empty:
                st.dataframe(regime_detail, width="stretch", hide_index=True)
                st.caption(f"팩터 {frame_asof_label(pd.DataFrame({k: v[0] for k, v in factor_series.items()}), kind='결정값')}"
                           f" · 조회 {now_kst_str()} KST — FRED 금리·스프레드는 발표 지연으로 며칠 전 결정값일 수 있습니다."
                           " 팩터별 날짜는 표의 기준일 열을 보세요.")
            missing = [label for label, *_ in REGIME_FACTORS if label not in factor_series]
            if missing:
                st.caption("조회 실패로 제외된 지표: " + ", ".join(missing))
            # --- 레짐 히스토리 (신규): 점수 시계열 + 국면 전환 구간 ---
            st.markdown("#### 레짐 점수 히스토리 — 국면이 어떻게 바뀌어 왔는가")
            st.markdown('<p class="section-note">매일 그날 기준 최근 1년 분포로 다시 계산한 점수입니다. '
                        '빨간 음영(65↑)은 Risk-On, 파란 음영(35↓)은 Risk-Off 구간이며, '
                        '점수 계산 방식은 위의 오늘 점수와 같습니다.</p>', unsafe_allow_html=True)
            hist = regime_history_series(factor_series)
            if hist is None or hist.empty:
                st.caption("히스토리를 그릴 만큼의 매크로 데이터가 모이지 않았습니다.")
            else:
                fh = go.Figure()
                fh.add_trace(go.Scatter(x=hist.index, y=hist.values, name="레짐 점수",
                                        line=dict(color=NAVY, width=2)))
                fh.add_hrect(y0=65, y1=100, fillcolor="rgba(192,57,43,0.07)", line_width=0,
                             annotation_text="Risk-On", annotation_position="top left")
                fh.add_hrect(y0=0, y1=35, fillcolor="rgba(36,86,166,0.08)", line_width=0,
                             annotation_text="Risk-Off", annotation_position="bottom left")
                fh.add_hline(y=65, line_dash="dot", line_color=UP)
                fh.add_hline(y=50, line_dash="dash", line_color="#B9BEC7")
                fh.add_hline(y=35, line_dash="dot", line_color=DOWN)
                fh.update_yaxes(range=[0, 100], title_text="레짐 점수")
                st.plotly_chart(style_fig(fh, height=420, title="매크로 레짐 점수 히스토리"), width="stretch")
                st.caption(f"히스토리 {series_range_label(hist, kind='결정값')}"
                           " · 0~100 점수라 로그 축은 적용하지 않습니다.")
                transitions = regime_transitions(hist)
                if not transitions.empty:
                    cur = transitions.iloc[-1]
                    n_switch = max(len(transitions) - 1, 0)
                    st.markdown(
                        f'<div class="insight">현재 <b>{cur["국면"]}</b> 국면이 <b>{int(cur["지속일수"])}일째</b> '
                        f'이어지고 있습니다 ({cur["시작일"]}부터). '
                        f'표시 기간 동안 국면 전환은 <b>{n_switch}번</b> 있었습니다.</div>',
                        unsafe_allow_html=True)
                    st.markdown("##### 국면 전환 이력 (최근 10개 구간)")
                    st.dataframe(transitions.tail(10).iloc[::-1], width="stretch", hide_index=True)
                download_csv(hist.to_frame(), "📥 레짐 점수 히스토리 CSV", "regime_history.csv")

    st.markdown("---")
    st.markdown("### 글로벌 다중 자산 비교")
    st.markdown('<p class="section-note">프리셋을 고르면 주식과 연관 매크로가 한 번에 세팅됩니다. '
                '왼쪽 축은 주식, 오른쪽 축은 매크로 지표이며 정규화 모드에서는 출발점을 0%로 통일합니다.</p>', unsafe_allow_html=True)
    preset_name = st.selectbox("매크로-주식 연관 프리셋", list(MACRO_PRESETS.keys()), key="t2_preset")
    preset_stocks, preset_macros, preset_desc = MACRO_PRESETS[preset_name]
    st.markdown(f'<div class="insight"><b>{preset_name}</b> — {preset_desc}</div>', unsafe_allow_html=True)
    c3, c4 = st.columns([1, 4])
    with c3:
        l_in = st.text_input("좌측 Y축 (주식, 쉼표 구분)", preset_stocks, key=f"t2_l_{preset_name}")
        r_in = st.multiselect("우측 Y축 (매크로 지표)", options=list(MACRO_DICT.keys()),
                               default=[m for m in preset_macros if m in MACRO_DICT],
                               key=f"t2_r_{preset_name}")
        norm = st.checkbox("정규화(%) — 출발점 통일", True, key="t2_norm")
        cp = st.slider("조회 기간(일)", 30, 3650, 1095, key="t2_p")
    with c4:
        left_list = [s.strip() for s in l_in.split(",") if s.strip()]
        m_df = fetch_multi(list(dict.fromkeys(left_list + r_in)), pd.Timestamp.now() - pd.Timedelta(days=cp))
        if m_df.empty:
            st.error("데이터를 불러오지 못했습니다.")
        else:
            f2 = make_subplots(specs=[[{"secondary_y": True}]])
            for i, a in enumerate(left_list):
                if a in m_df.columns:
                    base = m_df[a].dropna().iloc[0]
                    y = (m_df[a] / base - 1) * 100 if norm else m_df[a]
                    f2.add_trace(go.Scatter(x=m_df.index, y=y, name=f"[주식] {a}",
                                            line=dict(width=2.2, color=PALETTE[i % len(PALETTE)])), secondary_y=False)
            for j, a in enumerate(r_in):
                if a in m_df.columns:
                    base = m_df[a].dropna().iloc[0]
                    y = (m_df[a] / base - 1) * 100 if norm else m_df[a]
                    f2.add_trace(go.Scatter(x=m_df.index, y=y, name=f"[지표] {a}",
                                            line=dict(dash="dot", width=1.6, color=PALETTE[(j + 3) % len(PALETTE)])), secondary_y=True)
            _multi_log_ok = (not norm) and all(
                log_scale_eligible(m_df[a]) for a in left_list + r_in if a in m_df.columns)
            if log_toggle("t2_multi_log", disabled=not _multi_log_ok) and _multi_log_ok:
                apply_log_scale(f2, secondary_ys=[False, True])
            st.plotly_chart(style_fig(f2, height=600, title="다중 자산 비교"), width="stretch")
            st.caption(f"{frame_asof_label(m_df)} · 조회 {now_kst_str()} KST · 실시간 아님"
                       + ("" if _multi_log_ok else
                          " · 정규화(%) 모드이거나 음수·0 지표가 섞여 로그 축을 쓸 수 없습니다. "
                          "정규화를 끄고 양수 지표만 고르면 토글이 활성화됩니다."))

            # 성과 요약표 + 상관관계 (신규)
            rows = []
            for a in m_df.columns:
                s = perf_stats(m_df[a])
                if s:
                    rows.append({"자산": a, "수익률": pct(s["total_return"]), "CAGR": pct(s["cagr"]),
                                 "변동성": pct(s["vol"], 1).replace("+", ""), "샤프": f"{s['sharpe']:.2f}", "MDD": pct(s["mdd"])})
            if rows:
                st.markdown("#### 자산별 성과 요약")
                st.dataframe(pd.DataFrame(rows).set_index("자산"), width="stretch")
            if m_df.shape[1] > 1:
                cm = m_df.pct_change().corr()
                fc = go.Figure(go.Heatmap(z=cm.values, x=cm.columns, y=cm.columns, colorscale="RdBu",
                                          zmin=-1, zmax=1, text=np.round(cm.values, 2), texttemplate="%{text}",
                                          colorbar=dict(thickness=12, len=0.85)))
                fc.update_xaxes(tickangle=-30, tickfont=dict(size=10))
                fc.update_yaxes(tickfont=dict(size=10))
                st.plotly_chart(style_fig(fc, height=440, title="일별 수익률 상관관계"), width="stretch")
                st.caption("상관계수(-1~1) 히트맵이라 로그 축이 없습니다.")

            # --- 프리셋 종목 수급 프록시 비교 (버튼 뒤에서만 조회해 속도 유지) ---
            st.markdown("#### 프리셋 종목 수급 프록시 비교")
            st.markdown('<p class="section-note">위 주식들의 자금흐름 방향을 한 표로 비교합니다. '
                        '실제 외국인·기관 수급이 아니라 가격·거래량에서 추정한 프록시'
                        '(CMF·OBV·MFI 합산 -5~+5점)입니다.</p>', unsafe_allow_html=True)
            flow_targets = left_list[:10]
            if len(left_list) > 10:
                st.caption("종목이 많아 앞의 10개만 조회합니다.")
            if st.button("프리셋 종목 수급 프록시 조회", key="t2_flow_run"):
                flow_start = pd.Timestamp.now() - pd.Timedelta(days=180)
                with st.spinner("종목별 거래량 데이터 조회 중... (병렬 조회)"):
                    with ThreadPoolExecutor(max_workers=8) as ex:
                        ffuts = {ex.submit(fetch_data, a, flow_start): a for a in flow_targets}
                        flow_dfs = {}
                        for fut in as_completed(ffuts):
                            try:
                                d = fut.result()
                            except Exception:
                                d = None
                            if d is not None and not d.empty:
                                flow_dfs[ffuts[fut]] = d
                st.session_state["t2_flow_result"] = (
                    tuple(flow_targets), flow_proxy_table(flow_dfs),
                    [a for a in flow_targets if a not in flow_dfs], now_kst_str())
            flow_saved = st.session_state.get("t2_flow_result")
            if flow_saved and flow_saved[0] == tuple(flow_targets):
                _, flow_table, flow_failed, flow_at = flow_saved
                if flow_table.empty:
                    st.warning("수급 프록시를 계산할 거래량 데이터가 없습니다. "
                               "(지수·매크로 지표는 거래량이 없습니다)")
                else:
                    st.dataframe(flow_table.round(2), width="stretch", hide_index=True)
                    top_f, bot_f = flow_table.iloc[0], flow_table.iloc[-1]
                    st.markdown(
                        f'<div class="insight">프록시 기준 자금 유입이 가장 강한 쪽은 '
                        f'<b>{top_f["종목"]}</b>({top_f["판정"]}, {top_f["수급점수(-5~+5)"]:+.0f}점), '
                        f'가장 약한 쪽은 <b>{bot_f["종목"]}</b>({bot_f["판정"]}, '
                        f'{bot_f["수급점수(-5~+5)"]:+.0f}점)입니다. '
                        '매크로 방향과 수급이 같은 쪽을 가리키는지 위 차트와 함께 보세요.</div>',
                        unsafe_allow_html=True)
                    download_csv(flow_table, "📥 수급 프록시 비교 CSV", "preset_flow_proxy.csv")
                if flow_failed:
                    st.caption("조회 실패로 제외된 종목: " + ", ".join(flow_failed))
                st.caption(f"조회 시각 {flow_at} KST · 종목별 기준일은 표의 기준일 열 · 출처: Yahoo Finance 가격·거래량 (프록시 계산)")

            # --- 한국 종목 투자자별 실데이터 수급 (네이버, 프록시와 병기) ---
            st.markdown("#### 한국 종목 투자자별 수급 (실데이터)")
            st.markdown('<p class="section-note">위 프록시와 달리, 네이버 금융이 집계한 '
                        '외국인·기관·개인 순매수 실데이터입니다(최근 10거래일). '
                        '금액은 순매수 주식수 × 그날 종가로 추정한 값이라 실제 체결금액과 '
                        '다를 수 있습니다. 미국 종목은 해당 데이터가 없어 제외됩니다.</p>',
                        unsafe_allow_html=True)
            kr_flow_targets = [a for a in flow_targets if kr_stock_code(a)]
            if not kr_flow_targets:
                st.caption("프리셋에 한국 종목이 없어 표시할 실데이터 수급이 없습니다. "
                           "한국 종목을 포함한 프리셋을 골라 보세요.")
            elif st.button("투자자별 수급 조회 (네이버 금융)", key="t2_investor_run"):
                with st.spinner("네이버 금융 투자자별 매매동향 조회 중..."):
                    inv_table, inv_failed = fetch_investor_flows(
                        tuple(kr_flow_targets))
                st.session_state["t2_investor_result"] = (
                    tuple(kr_flow_targets), inv_table, inv_failed,
                    now_kst_str())
            inv_saved = st.session_state.get("t2_investor_result")
            if kr_flow_targets and inv_saved and \
                    inv_saved[0] == tuple(kr_flow_targets):
                _, inv_table, inv_failed, inv_at = inv_saved
                if inv_table.empty:
                    st.warning("투자자별 수급을 조회하지 못했습니다. "
                               "잠시 뒤 다시 눌러 보세요.")
                else:
                    st.dataframe(inv_table.round(1), width="stretch",
                                 hide_index=True)
                    top_i, bot_i = inv_table.iloc[0], inv_table.iloc[-1]
                    if len(inv_table) == 1:
                        inv_msg = (f'<b>{top_i["종목"]}</b> 최근 5일 외국인 추정 순매수 '
                                   f'{top_i["외국인 5일 추정금액(억원)"]:+,.0f}억원, '
                                   f'{top_i["판정(최근5일)"]}입니다.')
                    else:
                        inv_msg = (f'최근 5일 외국인 추정 순매수가 가장 큰 쪽은 '
                                   f'<b>{top_i["종목"]}</b>({top_i["외국인 5일 추정금액(억원)"]:+,.0f}억원, '
                                   f'{top_i["판정(최근5일)"]}), 가장 작은 쪽은 '
                                   f'<b>{bot_i["종목"]}</b>({bot_i["외국인 5일 추정금액(억원)"]:+,.0f}억원, '
                                   f'{bot_i["판정(최근5일)"]})입니다.')
                    st.markdown(
                        f'<div class="insight">{inv_msg} 위 프록시 점수와 방향이 같은지 '
                        '함께 보세요.</div>', unsafe_allow_html=True)
                    download_csv(inv_table, "📥 투자자별 수급 CSV",
                                 "investor_flow_naver.csv")
                if inv_failed:
                    st.caption("조회 실패로 제외된 종목: " + ", ".join(inv_failed))
                st.caption(f"조회 시각 {inv_at} KST · 종목별 기준일은 표의 기준일 열 · "
                           "출처: 네이버 금융 투자자별 매매동향 (금액은 종가 기준 추정)")

    st.markdown("---")
    st.markdown("### 단일 지표 절대값 듀얼 축 비교")
    st.markdown('<p class="section-note">정규화 없이 각 지표 고유의 단위(가격, %)를 유지한 1:1 비교 — 스프레드와 괴리를 볼 때 사용하세요.</p>', unsafe_allow_html=True)
    c5, c6 = st.columns([1, 4])
    with c5:
        abs_l_in = st.text_input("좌측 Y축 (단일 종목/티커)", "삼성전자", key="t2_abs_l")
        abs_l_single = abs_l_in.split(",")[0].strip() if abs_l_in else ""
        abs_r_in = st.selectbox("우측 Y축 (단일 매크로 지표)", options=list(MACRO_DICT.keys()),
                                index=list(MACRO_DICT.keys()).index("원/달러 환율"), key="t2_abs_r")
        abs_cp = st.slider("절대값 조회 기간(일)", 30, 3650, 1095, key="t2_abs_p")
        show_corr = st.checkbox("롤링 상관관계(60일) 표시", value=True, key="t2_abs_corr")
    with c6:
        if abs_l_single and abs_r_in:
            abs_df = fetch_multi([abs_l_single, abs_r_in], pd.Timestamp.now() - pd.Timedelta(days=abs_cp)).dropna()
            if not abs_df.empty and abs_df.shape[1] == 2:
                rows_n = 2 if show_corr else 1
                f_abs = make_subplots(rows=rows_n, cols=1, shared_xaxes=True,
                                      row_heights=[0.72, 0.28] if rows_n == 2 else [1.0],
                                      specs=[[{"secondary_y": True}]] + ([[{"secondary_y": False}]] if rows_n == 2 else []),
                                      vertical_spacing=0.06)
                f_abs.add_trace(go.Scatter(x=abs_df.index, y=abs_df[abs_l_single], name=f"[좌] {abs_l_single}",
                                           line=dict(color=TEAL, width=2.2)), row=1, col=1, secondary_y=False)
                f_abs.add_trace(go.Scatter(x=abs_df.index, y=abs_df[abs_r_in], name=f"[우] {abs_r_in}",
                                           line=dict(color=UP, dash="dot", width=2)), row=1, col=1, secondary_y=True)
                f_abs.update_yaxes(title_text=abs_l_single, secondary_y=False, showgrid=False, row=1, col=1)
                f_abs.update_yaxes(title_text=abs_r_in, secondary_y=True, showgrid=False, row=1, col=1)
                if show_corr:
                    rc = abs_df[abs_l_single].pct_change().rolling(60).corr(abs_df[abs_r_in].pct_change())
                    f_abs.add_trace(go.Scatter(x=abs_df.index, y=rc, name="롤링 상관 (60일)",
                                               line=dict(color=NAVY, width=1.6), fill="tozeroy",
                                               fillcolor="rgba(15,32,67,0.07)"), row=2, col=1)
                    f_abs.add_hline(y=0, line_color="#B9BEC7", row=2, col=1)
                _abs_l_ok = log_scale_eligible(abs_df[abs_l_single])
                _abs_r_ok = log_scale_eligible(abs_df[abs_r_in])
                if log_toggle("t2_abs_log", disabled=not (_abs_l_ok or _abs_r_ok)):
                    if _abs_l_ok:
                        apply_log_scale(f_abs, rows=[1], secondary_ys=[False])
                    if _abs_r_ok:
                        apply_log_scale(f_abs, rows=[1], secondary_ys=[True])
                st.plotly_chart(style_fig(f_abs, height=620, title=f"{abs_l_single} vs {abs_r_in} (절대값)"), width="stretch")
                st.caption(f"{abs_l_single} {asof_label(series_asof(abs_df[abs_l_single]))} · "
                           f"{abs_r_in} {asof_label(series_asof(abs_df[abs_r_in]), kind='결정값')}"
                           + ("" if (_abs_l_ok and _abs_r_ok) else
                              " · 로그 축은 양수인 쪽에만 적용됩니다"
                              f" (좌측 {'가능' if _abs_l_ok else '불가 — 음수·0 포함'},"
                              f" 우측 {'가능' if _abs_r_ok else '불가 — 음수·0 포함'}).")
                           + (" 롤링 상관 패널은 -1~1 범위라 선형 축을 유지합니다." if show_corr else ""))
                total_corr = abs_df[abs_l_single].pct_change().corr(abs_df[abs_r_in].pct_change())
                st.markdown(f'<div class="insight">전체 기간 일별 수익률 상관계수: <b>{total_corr:.2f}</b> — '
                            + ("두 자산이 대체로 같은 방향으로 움직였습니다." if total_corr > 0.3 else
                               "두 자산이 대체로 반대 방향으로 움직였습니다." if total_corr < -0.3 else
                               "두 자산 사이의 방향성 연관은 약했습니다.") + "</div>", unsafe_allow_html=True)
                with st.expander("일자별 절대값 데이터 표"):
                    st.dataframe(abs_df.sort_index(ascending=False).round(2), width="stretch")
                    download_csv(abs_df, "📥 비교 데이터 CSV", "dual_axis_compare.csv")
            else:
                st.warning("두 지표의 교집합 데이터가 충분하지 않습니다. 티커를 확인해 주세요.")

    # --- 종목의 매크로 민감도 + 선행-후행 상관 (신규, tab2 하단) ---
    st.markdown("---")
    st.markdown("### 종목의 매크로 민감도 — 어떤 매크로에 얼마나 흔들리는가")
    st.markdown('<p class="section-note">종목 일별 수익률을 각 매크로 변화에 회귀한 베타입니다. '
                '금리·스프레드는 변화폭(%p), 나머지는 변화율(%) 기준입니다. '
                'R²가 높을수록 그 매크로로 종목 움직임을 더 설명할 수 있다는 뜻입니다.</p>', unsafe_allow_html=True)
    sc1, sc2 = st.columns([1, 4])
    with sc1:
        sens_target = st.text_input("민감도를 볼 종목/티커", "NVDA", key="t2_sens_target")
        sens_days = st.slider("민감도 조회 기간(일)", 180, 1825, 1095, step=30, key="t2_sens_days")
        sens_run = st.button("매크로 민감도 계산", type="primary", key="t2_sens_run")
        leadlag_macro = st.selectbox(
            "선행-후행 상관을 볼 매크로",
            ["미국 10년물 국채금리", "달러 인덱스 (DXY)", "VIX (공포지수)", "WTI 원유 선물",
             "필라델피아 반도체 지수", "원/달러 환율", "미국 하이일드 스프레드"],
            key="t2_leadlag_macro")
    with sc2:
        if sens_run:
            sens_start = pd.Timestamp.now() - pd.Timedelta(days=sens_days)
            stock_df = fetch_data(sens_target, sens_start)
            if stock_df is None or stock_df.empty:
                st.warning(f"'{sens_target}' 데이터를 불러오지 못했습니다. 티커를 확인해 주세요.")
            else:
                sens_defs = [
                    ("미국 10년물 금리", "미국 10년물 국채금리", "diff"),
                    ("달러인덱스 DXY", "달러 인덱스 (DXY)", "pct"),
                    ("VIX", "VIX (공포지수)", "pct"),
                    ("WTI 원유 선물", "WTI 원유 선물", "pct"),
                    ("필라델피아 반도체 SOX", "필라델피아 반도체 지수", "pct"),
                    ("원/달러 환율", "원/달러 환율", "pct"),
                    ("하이일드 스프레드", "미국 하이일드 스프레드", "diff"),
                    ("금 선물", "금 선물 (Gold)", "pct"),
                    ("은 선물", "은 선물 (Silver)", "pct"),
                    ("천연가스 선물", "천연가스 선물 (Natural Gas)", "pct"),
                ]
                macro_map, transform_map = {}, {}
                with st.spinner("매크로 지표 조회 중... (병렬 조회)"):
                    with ThreadPoolExecutor(max_workers=8) as ex:
                        sfuts = {ex.submit(fetch_data, mk, sens_start): (lb, mk, tr)
                                 for lb, mk, tr in sens_defs}
                        for fut in as_completed(sfuts):
                            lb, _mk, tr = sfuts[fut]
                            try:
                                d = fut.result()
                            except Exception:
                                d = None
                            if d is not None and not d.empty:
                                macro_map[lb] = d["Close"]
                                transform_map[lb] = tr
                sens_df = macro_sensitivity(stock_df["Close"], macro_map, transform_map)
                st.caption(f"{sens_target} {series_range_label(stock_df['Close'])} · "
                           f"매크로 {frame_asof_label(pd.DataFrame(macro_map), kind='결정값') if macro_map else '기준일 미상'}")
                if sens_df.empty:
                    st.warning("민감도를 계산할 매크로 데이터가 부족합니다.")
                else:
                    st.dataframe(sens_df, width="stretch", hide_index=True)
                    top = sens_df.iloc[0]
                    direction = "같은 방향" if top["베타"] > 0 else "반대 방향"
                    st.markdown(
                        f'<div class="insight"><b>{sens_target}</b>는 최근 기간 <b>{top["매크로"]}</b>와 가장 강하게 연결됐습니다 '
                        f'(R² {top["R²"]:.3f}, 상관 {top["상관계수"]:+.2f}, {direction}). '
                        f'그 지표가 평소 변동폭(1σ)만큼 움직이면 종목은 약 {top["1σ 충격 시 예상수익률(%)"]:+.2f}% 움직이는 경향이 있었습니다. '
                        '단변량 회귀이므로 인과관계로 단정하지 마세요.</div>', unsafe_allow_html=True)
                    download_csv(sens_df, "📥 민감도 표 CSV", f"{sens_target}_macro_sensitivity.csv")
                # 선행-후행 상관
                ll_df_raw = fetch_data(leadlag_macro, sens_start)
                if ll_df_raw is not None and not ll_df_raw.empty:
                    ll_transform = "diff" if leadlag_macro in ("미국 10년물 국채금리", "미국 하이일드 스프레드") else "pct"
                    ll = lead_lag_correlation(stock_df["Close"], ll_df_raw["Close"], ll_transform, max_lag=20)
                    if not ll.empty and ll["상관계수"].notna().any():
                        best = ll.loc[ll["상관계수"].abs().idxmax()]
                        fl = go.Figure(go.Bar(x=ll["lag(일)"], y=ll["상관계수"],
                                              marker_color=np.where(ll["lag(일)"] == best["lag(일)"], UP, NAVY2)))
                        fl.add_hline(y=0, line_color="#5B6472")
                        fl.update_xaxes(title_text="lag (일) — 양수면 매크로가 먼저 움직임")
                        fl.update_yaxes(title_text="상관계수")
                        st.plotly_chart(style_fig(fl, height=420,
                                                  title=f"{sens_target} vs {leadlag_macro} 선행-후행 상관"),
                                        width="stretch")
                        st.caption("상관계수(-1~1) 차트라 로그 축을 적용하지 않습니다.")
                        lag_txt = (f"매크로가 약 {int(best['lag(일)'])}일 먼저 움직일 때" if best["lag(일)"] > 0 else
                                   f"종목이 약 {int(-best['lag(일)'])}일 먼저 움직일 때" if best["lag(일)"] < 0 else
                                   "같은 날 움직일 때")
                        st.markdown(f'<div class="insight">가장 강한 연결은 {lag_txt} 나타났습니다 '
                                    f'(상관 {best["상관계수"]:+.2f}). 우연일 수 있으니 다른 기간에서도 유지되는지 확인하세요.</div>',
                                    unsafe_allow_html=True)

# ---------------- [탭 3] 섹터 밸류에이션 ----------------
with tab3:
    cv1, cv2 = st.columns([1, 4])
    with cv1:
        st.subheader("섹터 상대 가치")
        t_a = st.text_input("대상 종목", "NVDA", key="t3_a")
        at, ap = find_theme_and_peers(t_a)
        st_theme = st.selectbox("섹터/테마", list(THEME_MAP.keys()),
                                index=list(THEME_MAP.keys()).index(at) if at in THEME_MAP else 0, key="t3_theme")
        fp = ap if st_theme == at else ", ".join(THEME_MAP[st_theme])
        pa = st.text_area("비교 피어 그룹", value=fp, key=f"p_list_{t_a}_{st_theme}")
    with cv2:
        if t_a:
            df_3y = fetch_data(t_a, pd.Timestamp.now() - pd.Timedelta(days=1095))
            if df_3y is not None and not df_3y.empty:
                f3 = go.Figure(go.Scatter(x=df_3y.index, y=df_3y["Close"], name=t_a, line=dict(color=NAVY, width=2.2)))
                _t3_log_ok = log_scale_eligible(df_3y["Close"])
                if log_toggle("t3_price_log", disabled=not _t3_log_ok) and _t3_log_ok:
                    apply_log_scale(f3)
                st.plotly_chart(style_fig(f3, height=420, title=f"{t_a} · 최근 3년 주가"), width="stretch")
                st.caption(f"{t_a} {asof_label(df_3y.index[-1])}")
            st.markdown("#### 섹터 내 경쟁사 펀더멘털 비교")
            st.markdown('<p class="section-note">출처: Yahoo Finance(info, 비면 재무제표로 계산), '
                        '한국 종목은 그래도 비는 지표를 네이버 금융으로 채워 표 출처 열에 명시합니다. '
                        '음수 PER은 적자라 \'싸다\'는 뜻이 아니며, 산점도와 피어 중앙값에서 제외합니다. '
                        '시총 단위는 10억 달러이며 국내 종목도 달러 환산값입니다.</p>', unsafe_allow_html=True)
            pl = list(dict.fromkeys([t_a] + [x.strip() for x in pa.split(",") if x.strip()]))
            # 펀더멘털은 종목마다 info+재무제표를 여러 번 조회해 첫 로딩이 무겁다.
            # 예전에는 탭을 열지도 않았는데 매번 자동 실행됐다. 버튼을 눌러야
            # 실행하고, 결과는 1시간 캐시돼 다음 로딩은 바로 표시된다.
            if st.button("펀더멘털 비교 실행", type="primary", key="t3_run_btn"):
                st.session_state["t3_run"] = True
            if not st.session_state.get("t3_run"):
                st.info("펀더멘털 비교는 종목마다 여러 번 조회해 첫 로딩이 깁니다. "
                        "위 버튼을 누르면 실행하고, 이후 1시간은 캐시로 바로 표시됩니다.")
                res, failed_peers = [], []
            else:
                with st.spinner("펀더멘털 로딩 중... (병렬 조회, 1시간 캐시)"):
                    res, failed_peers = fetch_fundamentals(tuple(pl), t_a)
            if st.session_state.get("t3_run"):
                st.caption(f"조회 시각 {now_kst_str()} KST · 성공 {len(res)}/{len(pl)}종목"
                           " · 지표 기준: 최근 공시·전일 종가 (실시간 아님)")
            if failed_peers:
                st.caption("조회 실패로 제외된 종목: " + ", ".join(failed_peers)
                           + " (해외 서버에서 Yahoo 조회가 간헐적으로 막힐 수 있습니다)")
            if res:
                vdf = pd.DataFrame(res)
                summary = summarize_valuation(vdf, t_a)
                if summary:
                    parts = []
                    for col, (t, med) in summary.items():
                        unit = "%" if col.endswith("(%)") else "배"
                        rel = "높음" if t > med else "낮음"
                        parts.append(f"{col} {t:,.2f}{unit} (피어 중앙값 {med:,.2f}{unit}보다 {rel})")
                    st.markdown(f'<div class="insight"><b>{t_a}</b> — ' + " · ".join(parts) + "</div>",
                                unsafe_allow_html=True)
                st.dataframe(
                    valuation_display_frame(vdf).style.apply(
                        lambda _: valuation_cell_colors(vdf), axis=None),
                    width="stretch",
                )
                st.caption("— 표시는 조회 불가·오값으로 제외된 결측입니다 (0이 아닙니다).")
                # PER x ROE 산점도: 양수 Fwd PER만 (음수=적자를 '싼 종목'으로 그리지 않음)
                sdf = vdf.dropna(subset=["Fwd PER", "ROE(%)"]).copy()
                sdf = sdf[sdf["Fwd PER"] > 0]
                if len(sdf) >= 2:
                    # 시총이 비어 있으면 버블 크기가 깨지므로 중앙값/1로 채운다
                    sdf["시총(10억$)"] = sdf["시총(10억$)"].fillna(sdf["시총(10억$)"].median()).fillna(1).clip(lower=0.1)
                    fs = px.scatter(sdf, x="Fwd PER", y="ROE(%)", size="시총(10억$)", color="대상여부",
                                    text="종목명", color_discrete_map={"대상": UP, "피어": NAVY},
                                    labels={"Fwd PER": "Forward PER (배)", "ROE(%)": "ROE (%)"})
                    fs.update_traces(textposition="top center", textfont=dict(size=10))
                    if log_toggle("t3_scatter_log", "📐 로그 스케일 (X축 · Fwd PER)"):
                        apply_log_scale(fs, axis="x")
                    st.plotly_chart(style_fig(fs, height=460, title="밸류에이션 맵 — 싸면서(Fwd PER↓) 잘 버는(ROE↑) 종목 찾기"), width="stretch")
                    st.caption("ROE는 음수가 될 수 있어 Y축은 선형으로 두고, 양수인 Fwd PER(X축)만 로그로 바꿀 수 있습니다.")
                elif len(vdf) >= 2:
                    st.caption("Fwd PER·ROE가 모두 있는 종목이 2개 미만이라 밸류에이션 맵은 생략했습니다.")
                download_csv(vdf, "📥 밸류에이션 표 CSV", "valuation_peers.csv")
            elif yf is not None and st.session_state.get("t3_run"):
                st.warning("펀더멘털 데이터를 가져오지 못했습니다. 잠시 후 다시 시도하거나 종목명을 티커로 바꿔 보세요.")


# ---------------- [탭 4] 포트폴리오 ----------------
with tab4:
    st.markdown("### 포트폴리오 백테스트")
    st.markdown('<p class="section-note">상관관계, 누적 성과, 낙폭, 그리고 벤치마크(SPY) 대비 성과를 함께 봅니다. 월간 리밸런싱 시뮬레이션도 지원합니다.</p>', unsafe_allow_html=True)
    ct4_1, ct4_2 = st.columns([1, 4])
    with ct4_1:
        preset_name = st.selectbox("자산군 프리셋", list(PORTFOLIO_PRESETS.keys()),
                                   key="t4_preset",
                                   help="프리셋은 과거 백테스트의 출발점일 뿐 추천 배분이 아닙니다.")
        preset_weights = PORTFOLIO_PRESETS[preset_name]
        pt = st.text_input("분석 자산 (쉼표 구분)", "QQQ, SPY, AAPL, MSFT, GLD", key="t4_t")
        if preset_weights:
            pt = ", ".join(preset_weights.keys())
            st.caption("프리셋 적용 중: " + " · ".join(
                f"{a} {w:g}%" for a, w in preset_weights.items())
                + " (직접 입력으로 바꾸려면 프리셋을 '직접 입력'으로)")
        pp = st.slider("백테스트 기간 (일)", 30, 3650, 1095, key="t4_p")
        ps = pd.Timestamp.now() - pd.Timedelta(days=pp)
        rebalance = st.selectbox("리밸런싱", ["없음 (Buy & Hold)", "월간", "분기"], index=1, key="t4_reb")
    with ct4_2:
        if pt:
            al = list(dict.fromkeys([s.strip() for s in pt.split(",") if s.strip()]))
            df_m = fetch_multi(al, ps)
            if not df_m.empty and df_m.shape[1] > 1:
                st.caption(f"가격 데이터 {series_range_label(df_m.iloc[:, 0])} · {frame_asof_label(df_m)}"
                           f" · 조회 {now_kst_str()} KST")
                rd = df_m.pct_change().dropna()
                cm = rd.corr()
                st.subheader("상관관계 히트맵")
                fc = go.Figure(go.Heatmap(z=cm.values, x=cm.columns, y=cm.columns, colorscale="RdBu",
                                          zmin=-1, zmax=1, text=np.round(cm.values, 2), texttemplate="%{text}",
                                          colorbar=dict(thickness=12, len=0.85)))
                fc.update_xaxes(tickangle=-30, tickfont=dict(size=10))
                fc.update_yaxes(tickfont=dict(size=10))
                st.plotly_chart(style_fig(fc, height=460), width="stretch")
                st.caption("상관계수(-1~1) 히트맵이라 로그 축이 없습니다.")

                st.subheader("성과 시뮬레이터")
                sa = st.multiselect("편입 자산", options=list(df_m.columns),
                                    default=list(df_m.columns) if preset_weights else list(df_m.columns)[:3],
                                    key=f"t4_sa_{preset_name}")
                if sa:
                    cl = st.columns(len(sa)); wi = []
                    for i, a in enumerate(sa):
                        with cl[i]:
                            wi.append(st.number_input(f"{a} 비중", 0.0,
                                                      value=float(preset_weights.get(a, 10.0)),
                                                      key=f"w_{preset_name}_{a}"))
                    tw = sum(wi)
                    if tw > 0:
                        nw = np.array([w / tw for w in wi])
                        if rebalance == "없음 (Buy & Hold)":
                            pr = (rd[sa] * nw).sum(axis=1)
                            cr = (1 + pr).cumprod() * 100
                        else:
                            # 기간 단위 리밸런싱: 기간 안에서는 비중이 가격과 함께 drift, 기간이 바뀌면 목표비중으로 복원
                            freq_r = "ME" if rebalance == "월간" else "QE"
                            prices_sa = df_m[sa]
                            cr = pd.Series(index=prices_sa.index, dtype=float)
                            base_value = 100.0
                            periods = prices_sa.index.to_period("M" if freq_r == "ME" else "Q")
                            for per in dict.fromkeys(periods):
                                seg = prices_sa[periods == per]
                                if len(seg) == 0:
                                    continue
                                rel = seg / seg.iloc[0]
                                seg_val = base_value * (rel * nw).sum(axis=1)
                                cr.loc[seg.index] = seg_val.values
                                base_value = float(seg_val.iloc[-1])
                            cr = cr.ffill().fillna(100.0)
                            pr = cr.pct_change().fillna(0)
                        rm = cr.cummax(); dd = cr / rm - 1
                        fb = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.05)
                        fb.add_trace(go.Scatter(x=cr.index, y=cr, name="포트폴리오", line=dict(color=NAVY, width=2.2)), 1, 1)
                        # 벤치마크 (신규)
                        if "SPY" in df_m.columns:
                            bench = df_m["SPY"] / df_m["SPY"].iloc[0] * 100
                            fb.add_trace(go.Scatter(x=bench.index, y=bench, name="벤치마크 SPY",
                                                    line=dict(color=GOLD, width=1.6, dash="dash")), 1, 1)
                        fb.add_trace(go.Scatter(x=dd.index, y=dd * 100, name="Drawdown",
                                                line=dict(color=UP), fill="tozeroy", fillcolor="rgba(192,57,43,0.12)"), 2, 1)
                        _cum_log_ok = log_scale_eligible(cr)
                        if log_toggle("t4_cum_log", "📐 누적 성과 로그 스케일 (Y축)",
                                      disabled=not _cum_log_ok) and _cum_log_ok:
                            apply_log_scale(fb, rows=[1])
                        st.plotly_chart(style_fig(fb, height=680, title=f"누적 성과 · {rebalance}"), width="stretch")
                        st.caption("로그 토글은 누적 성과(시작=100) 패널에만 적용됩니다. 아래 낙폭(Drawdown)은 음수라 선형 축을 유지합니다.")
                        pstats = perf_stats(cr)
                        metric_row([
                            ("누적 수익률", pct(cr.iloc[-1] / 100 - 1)),
                            ("CAGR", pct(pstats.get("cagr", np.nan))),
                            ("연 변동성", pct(pstats.get("vol", np.nan), 1).replace("+", "")),
                            ("샤프 지수", f"{pstats.get('sharpe', np.nan):.2f}"),
                            ("최대 낙폭 (MDD)", pct(dd.min())),
                        ], per_row=3)
                        # 자산별 기여도 (신규)
                        contrib = (rd[sa].mean() * 252 * nw)
                        contrib_df = pd.DataFrame({"자산": sa, "목표비중(%)": nw * 100, "연 기대수익 기여(%)": contrib * 100}).round(2)
                        st.markdown("#### 자산별 비중 · 수익 기여도")
                        st.dataframe(contrib_df.set_index("자산"), width="stretch")

                        # 최적 비중 (신규): 동일비중·최소분산·최대샤프 비교 + 무작위 포트폴리오 산포도
                        st.markdown("#### 최적 비중 — 최소분산 · 최대샤프")
                        st.markdown('<p class="section-note">과거 일별 수익률의 평균·공분산으로 계산한 시뮬레이션입니다. '
                                    '비용·세금 미반영, 미래 수익을 보장하지 않으며, 최적 비중은 과거 데이터에 민감해 그대로 따라 하면 안 됩니다.</p>', unsafe_allow_html=True)
                        opt = portfolio_optimization(rd[sa])
                        if opt:
                            st.dataframe(opt["weights"], width="stretch")
                            st.dataframe(opt["stats"], width="stretch")
                            cloud = opt["cloud"]
                            fig_opt = go.Figure()
                            fig_opt.add_trace(go.Scatter(x=cloud["연 변동성(%)"], y=cloud["연 기대수익률(%)"],
                                                         mode="markers", name="무작위 포트폴리오(500개)",
                                                         marker=dict(size=3, color="#B9C2CF", opacity=0.6)))
                            opt_colors = {"동일비중": SLATE, "최소분산": TEAL, "최대샤프": NAVY}
                            for strat in opt["stats"].index:
                                fig_opt.add_trace(go.Scatter(
                                    x=[opt["stats"].loc[strat, "연 변동성(%)"]],
                                    y=[opt["stats"].loc[strat, "연 기대수익률(%)"]],
                                    mode="markers+text", name=strat, text=[strat], textposition="top center",
                                    marker=dict(size=12, color=opt_colors.get(strat, NAVY),
                                                line=dict(color="#FFFFFF", width=1.5))))
                            fig_opt.update_layout(xaxis_title="연 변동성(%)", yaxis_title="연 기대수익률(%)")
                            _front_log_ok = log_scale_eligible(cloud["연 변동성(%)"])
                            if log_toggle("t4_frontier_log", "📐 로그 스케일 (X축 · 변동성)",
                                          disabled=not _front_log_ok) and _front_log_ok:
                                apply_log_scale(fig_opt, axis="x")
                            st.plotly_chart(style_fig(fig_opt, height=460, title="효율적 프론티어 근사 (무작위 포트폴리오 산포도)"), width="stretch")
                            st.caption("기대수익률(Y축)은 음수가 될 수 있어 선형으로 두고, 변동성(X축)만 로그로 바꿀 수 있습니다.")

# ---------------- [탭 5] 배당 트래커 ----------------
with tab5:
    st.markdown("### 배당 분석 · 지급 이력")
    cv5_1, cv5_2 = st.columns([1, 4])
    with cv5_1:
        target_t5 = st.text_input("분석할 종목/티커", "AAPL", key="t5_target")
        show_div_on_chart = st.checkbox("차트에 배당 금액 표기", value=True, key="t5_show_marks")
        end_date = pd.Timestamp.now()
        start_date_5y = end_date - pd.Timedelta(days=5 * 365)
    with cv5_2:
        if target_t5 and yf is None:
            st.warning("yfinance를 불러오지 못해 배당 조회를 할 수 없습니다.")
        elif target_t5 and yf is not None:
            ticker_yf = get_yf_ticker(target_t5)
            try:
                df_price, divs = fetch_dividend_history(
                    ticker_yf, normalize_start_date(start_date_5y))
            except Exception:
                df_price, divs = pd.DataFrame(), pd.Series(
                    dtype=float, index=pd.DatetimeIndex([]))
                st.warning(f"'{target_t5}' 주가 데이터를 불러오지 못했습니다. 티커를 확인하거나 잠시 후 다시 시도해 주세요.")
            if df_price is not None and not df_price.empty:
                divs_5y = divs[divs.index >= start_date_5y] if len(divs) else divs
                is_kr = ticker_yf.endswith((".KS", ".KQ"))
                unit = "원" if is_kr else "$"

                fig_div = go.Figure()
                fig_div.add_trace(go.Scatter(x=df_price.index, y=df_price["Close"], mode="lines",
                                             name="주가", line=dict(color=NAVY, width=1.6)))
                div_plot_data = pd.DataFrame()
                if not divs_5y.empty:
                    div_display_df = pd.DataFrame(divs_5y).rename(columns={"Dividends": "Amount"})
                    if list(div_display_df.columns) == [] or "Amount" not in div_display_df.columns:
                        div_display_df.columns = ["Amount"]
                    div_plot_data = pd.merge_asof(div_display_df.sort_index(), df_price[["Close"]].sort_index(),
                                                  left_index=True, right_index=True, direction="backward")
                    if show_div_on_chart:
                        fig_div.add_trace(go.Scatter(
                            x=div_plot_data.index, y=div_plot_data["Close"], mode="markers+text",
                            marker=dict(color=GOLD, size=10, symbol="diamond"), name="배당 지급",
                            text=[f"{unit}{v:,.2f}" if not is_kr else f"{v:,.0f}원" for v in div_plot_data["Amount"]],
                            textposition="top center"))
                _t5_log_ok = log_scale_eligible(df_price["Close"])
                if log_toggle("t5_price_log", disabled=not _t5_log_ok) and _t5_log_ok:
                    apply_log_scale(fig_div)
                st.plotly_chart(style_fig(fig_div, height=440, title=f"{target_t5} 주가 · 배당 시점"), width="stretch")
                st.caption(f"주가 {asof_label(df_price.index[-1])}"
                           + (f" · 마지막 배당락일 {asof_short(divs_5y.index[-1])}" if len(divs_5y) else "")
                           + f" · 조회 {now_kst_str()} KST")

                if not div_plot_data.empty:
                    div_table = div_plot_data.copy().sort_index(ascending=False)
                    raw_yields = (div_table["Amount"] / div_table["Close"]) * 100
                    _last_close = df_price["Close"].dropna().iloc[-1]
                    _div_sum = dividend_summary(
                        divs_5y, _last_close, end_date=df_price.index[-1],
                        window_start=start_date_5y)
                    annual_div = _div_sum["annual"]
                    _cagr = _div_sum["complete_cagr_pct"]
                    growth_txt = (f"{_cagr:+.1f}% / 년" if np.isfinite(_cagr)
                                  else "— (완전한 연도 부족)")
                    # 배당수익률을 같은 통화권의 국채금리와 나란히 본다.
                    # 한국 3년물은 FRED 월간 시리즈라 기준일이 늦을 수 있어
                    # 기준일을 캡션에 그대로 적는다.
                    _bench_label = ("한국 3년물 국채금리" if is_kr
                                    else "미국 10년물 국채금리")
                    _bench_pct, _bench_asof = np.nan, None
                    try:
                        _bench_df = fetch_data(
                            _bench_label, end_date - pd.Timedelta(days=730))
                        if _bench_df is not None and not _bench_df.empty:
                            _bench_s = _bench_df["Close"].dropna()
                            if len(_bench_s):
                                _bench_pct = float(_bench_s.iloc[-1])
                                _bench_asof = _bench_s.index[-1]
                    except Exception:
                        pass
                    _spread = (_div_sum["ttm_yield_pct"] - _bench_pct
                               if np.isfinite(_div_sum["ttm_yield_pct"])
                               and np.isfinite(_bench_pct) else np.nan)
                    show = pd.DataFrame({
                        "배당금": div_table["Amount"], "배당락일 주가": div_table["Close"],
                        "1회 지급수익률(%)": raw_yields,
                    })
                    show.index = show.index.strftime("%Y-%m-%d")
                    st.markdown("#### 최근 5년 배당 내역")
                    st.dataframe(show.round(4), width="stretch")
                    metric_row([
                        ("TTM 배당금 (최근 365일)",
                         f"{_div_sum['ttm_amount']:,.2f} {unit}"),
                        ("TTM 배당수익률",
                         f"{_div_sum['ttm_yield_pct']:.2f}%"
                         if np.isfinite(_div_sum["ttm_yield_pct"]) else "—"),
                        (f"{_bench_label} 대비",
                         f"{_spread:+.2f}%p" if np.isfinite(_spread) else "—"),
                        ("지급 주기 · TTM 지급",
                         f"{_div_sum['frequency']} · {_div_sum['payments_ttm']}회"),
                        ("연 배당 성장률 (완전한 연도)",
                         growth_txt),
                        ("성장 / 삭감 연도 (완전한 연도)",
                         f"{_div_sum['growth_years']}회 / {_div_sum['cut_years']}회"),
                        ("5년 누적 배당금", f"{divs_5y.sum():,.2f} {unit}"),
                        ("회당 평균 배당금", f"{divs_5y.mean():,.2f} {unit}"),
                        ("5년 지급 횟수", f"{len(divs_5y)}회"),
                    ], per_row=3)
                    st.markdown(
                        '<div class="insight"><b>금리 대비 배당</b> — '
                        + dividend_spread_text(_div_sum, _bench_label, _bench_pct)
                        + "</div>", unsafe_allow_html=True)
                    st.caption(
                        f"TTM은 주가 {asof_label(df_price.index[-1])} 최근 "
                        f"365일 실제 지급액입니다(미래 배당 보장 아님). "
                        f"{_bench_label} {asof_label(_bench_asof, kind='결정값')} · "
                        "출처: Yahoo Finance 배당 이력 · FRED 금리 · "
                        "주가·배당 조회는 최대 6시간 캐시됩니다.")
                    # 연도별 배당금: 부분 연도는 금색으로 구분한다
                    if len(annual_div) >= 1:
                        _complete_years = set(_div_sum["complete_annual"].index)
                        _bar_colors = [NAVY if y in _complete_years else GOLD
                                       for y in annual_div.index]
                        fa = go.Figure(go.Bar(x=annual_div.index.astype(str), y=annual_div.values,
                                              marker_color=_bar_colors, name="연간 배당 합계"))
                        fa.add_trace(go.Scatter(x=annual_div.index.astype(str), y=annual_div.cumsum(),
                                                name="누적 배당", line=dict(color=GOLD, width=2.2), yaxis="y2"))
                        fa.update_layout(yaxis2=dict(overlaying="y", side="right", showgrid=False))
                        st.plotly_chart(style_fig(fa, height=380, title="연도별 배당금 · 누적 배당"), width="stretch")
                        st.caption("금색 막대는 조회 시작 해·올해 같은 부분 연도라 성장률 계산에서 제외했습니다. "
                                   "막대 차트는 로그 축에서 막대 길이가 왜곡돼 로그 토글을 달지 않았습니다.")
                else:
                    st.info("최근 5년 내 배당 지급 이력이 없습니다.")

# ---------------- [탭 6] 퀀트 스크리너 ----------------
with tab6:
    FACTOR_CONFIG = {
        "PER (Fwd / 낮을수록)": {"field": "forwardPE", "ascending": True},
        "PBR (낮을수록)": {"field": "priceToBook", "ascending": True},
        "POR (PSR / 낮을수록)": {"field": "priceToSalesTrailing12Months", "ascending": True},
        "EV/EBITDA (낮을수록)": {"field": "enterpriseToEbitda", "ascending": True},
        "ROE (%) (높을수록)": {"field": "returnOnEquity", "ascending": False},
        "매출 성장률 (%) (높을수록)": {"field": "revenueGrowth", "ascending": False},
        "이익 성장률 (%) (높을수록)": {"field": "earningsQuarterlyGrowth", "ascending": False},
        "배당수익률 (%) (높을수록)": {"field": "dividendYield", "ascending": False},
    }

    @st.cache_data(ttl=3600, show_spinner=False)
    def fetch_screener_data_100(market_type):
        # 100종목을 병렬(8워커)로 조회한다. 일부가 실패해도 전체가 멈추지 않도록
        # 실패 목록을 따로 모아 반환하고, 성공한 종목만으로 랭킹을 만든다.
        # 반환: (DataFrame, 실패 종목 목록, 조회 시각 문자열)
        target_list = list(dict.fromkeys(
            TOP_US_100 if market_type.startswith("미국") else TOP_KR_100_NAMES))
        fetched_at = now_kst_str()
        if yf is None and market_type.startswith("미국"):
            return pd.DataFrame(), target_list, fetched_at

        def _fetch_one(name):
            row = None
            if yf is not None:
                row = screener_row_from_info(name, yf.Ticker(get_yf_ticker(name)).info)
            # 한국 종목은 Yahoo 조회 실패·핵심 지표 결측/오값 시 네이버 금융으로
            # 채운다(사용자 지시 "야후 조회 안 되는 건 네이버로"). 출처 열에 명시.
            if kr_stock_code(name) and screener_needs_naver(row):
                naver_row = screener_row_from_valuation(
                    name, fetch_naver_fundamental(name, False))
                row = merge_screener_row(row, naver_row)
            return row

        rows_by_name, failures = {}, []
        progress_bar = st.progress(0, text=f"{market_type} 지표 스캔 중...")
        done = 0
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(_fetch_one, name): name for name in target_list}
            for fut in as_completed(futures):
                name = futures[fut]
                try:
                    row = fut.result()
                except Exception:
                    row = None
                if row is None:
                    failures.append(name)
                else:
                    rows_by_name[name] = row
                done += 1
                progress_bar.progress(done / len(target_list),
                                      text=f"{market_type} 스캔 중... {done}/{len(target_list)} (성공 {len(rows_by_name)} · 실패 {len(failures)})")
        progress_bar.empty()
        # 원래 목록 순서를 유지해 결과가 매번 같은 순서로 나오게 한다
        res = [rows_by_name[n] for n in target_list if n in rows_by_name]
        failures = [n for n in target_list if n in set(failures)]
        return pd.DataFrame(res), failures, fetched_at

    st.markdown("### 대형주 멀티팩터 퀀트 스크리너")
    col_q1, col_q2 = st.columns([1, 4])
    with col_q1:
        market_sel = st.radio("분석 시장", [f"미국 대형주 ({len(TOP_US_100)}종목)",
                                          f"한국 대형주 ({len(TOP_KR_100_NAMES)}종목)"])
        factors_sel = st.multiselect("순위 합산 지표", list(FACTOR_CONFIG.keys()),
                                     default=["PER (Fwd / 낮을수록)", "EV/EBITDA (낮을수록)", "ROE (%) (높을수록)", "이익 성장률 (%) (높을수록)"])
        top_n = st.slider("표시 종목 수", 10, 50, 20, step=5)
        _n_universe = len(TOP_US_100) if market_sel.startswith("미국") else len(TOP_KR_100_NAMES)
        st.caption(f"{_n_universe}종목을 병렬 조회합니다. 첫 실행은 수십 초~수 분 걸릴 수 있고, 결과는 1시간 캐시됩니다. "
                   "적자 등으로 PER·PBR 등이 0 이하인 종목은 해당 지표에서 최하위로 처리됩니다.")
        run_btn = st.button("랭킹 분석 실행", type="primary")
    with col_q2:
        if run_btn and factors_sel:
            _t0 = time.time()
            df_quant, failures, fetched_at = fetch_screener_data_100(market_sel)
            st.caption(f"조회 시각 {fetched_at} KST · 성공 {len(df_quant)}종목 / 실패 {len(failures)}종목 · "
                       f"{time.time() - _t0:.1f}초 (캐시 적중 시 즉시 표시) · 출처: Yahoo Finance"
                       " (한국 종목 결측·오값은 네이버 금융 보완, 종목별 출처 열 참고)"
                       " · 지표 기준: 최근 공시·전일 종가 (실시간 아님)")
            if failures:
                with st.expander(f"조회 실패 {len(failures)}종목 (랭킹에서 제외됨)"):
                    st.write(", ".join(failures))
                    st.caption("해외 서버에서 Yahoo 조회가 간헐적으로 막히거나 속도가 제한될 수 있습니다. "
                               "실패가 많으면 잠시 후 다시 실행해 주세요.")
            if not df_quant.empty:
                df_rank, rank_columns = rank_screener(df_quant, factors_sel, FACTOR_CONFIG)
                rename_map = {"forwardPE": "PER", "priceToBook": "PBR", "priceToSalesTrailing12Months": "POR(PSR)",
                              "enterpriseToEbitda": "EV/EBITDA", "returnOnEquity": "ROE(%)",
                              "revenueGrowth": "매출성장(%)", "earningsQuarterlyGrowth": "이익성장(%)", "dividendYield": "배당(%)"}
                display_cols = ["종합 순위", "종목명", "종합점수(100)", "합산 점수"] + rank_columns + [FACTOR_CONFIG[f]["field"] for f in factors_sel]
                if "데이터 출처" in df_rank.columns:
                    display_cols = display_cols + ["데이터 출처"]
                df_display = (df_rank[display_cols].sort_values("종합 순위").head(top_n)
                              .reset_index(drop=True).rename(columns=rename_map).round(2))
                st.markdown(f"#### {market_sel} 종합 퀀트 랭킹 · Top {top_n}")
                st.dataframe(df_display.style.background_gradient(subset=["종합점수(100)"], cmap="Greens"),
                             width="stretch", height=560)
                st.success("선택한 팩터들의 등수 합산이 가장 낮은 종목이 상단에 옵니다. 종합점수(100)는 그 순위를 0~100으로 환산한 값입니다.")
                download_csv(df_rank.sort_values("종합 순위"), "📥 전체 랭킹 CSV", "quant_ranking.csv")
            else:
                st.warning("스크리너 데이터를 가져오지 못했습니다. Yahoo 조회가 막힌 상태일 수 있으니 잠시 후 다시 실행해 주세요.")


# ---------------- [탭 7] 파생·수급 관제 (실데이터 프록시) ----------------
with tab7:
    st.markdown("### 코스피200 · 수급 프록시 관제")
    st.markdown(
        '<div class="insight"><b>이 탭의 실제 데이터:</b> KOSPI200 지수(^KS200)와 KODEX200(069500)의 '
        '가격·거래량에서 계산한 수급 프록시(OBV·MFI·CMF·거래량 급증률)입니다. '
        '외국인/기관/개인 투자자별 선물 포지션은 KRX 유료·제한 데이터라 무료 경로로는 가져올 수 없어, '
        '아래 접힌 영역의 시뮬레이션으로만 형태를 보여줍니다. 시뮬레이션 숫자는 실제 포지션이 아닙니다.</div>',
        unsafe_allow_html=True)
    col_p1, col_p2 = st.columns([1, 4])
    with col_p1:
        st.subheader("관제 설정")
        p_days = st.slider("조회 기간(일)", 90, 1825, 730, step=30, key="t7_days")
        show_sim = st.checkbox("시뮬레이션 영역 표시 (가상 데이터)", value=False, key="t7_sim")
    with col_p2:
        p_start_dt = pd.Timestamp.now() - pd.Timedelta(days=p_days)
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_ks = ex.submit(fetch_data, "^KS200", p_start_dt)
            f_kx = ex.submit(fetch_data, "069500.KS", p_start_dt)
            ks200, kodex = f_ks.result(), f_kx.result()
        if (ks200 is None or ks200.empty) and (kodex is None or kodex.empty):
            st.warning("KOSPI200/KODEX200 데이터를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
        else:
            # 실제 지수 + ETF 수급 프록시
            fig_r = make_subplots(rows=2, cols=1, shared_xaxes=True,
                                  row_heights=[0.62, 0.38], vertical_spacing=0.07)
            if ks200 is not None and not ks200.empty:
                s = ks200["Close"] / ks200["Close"].iloc[0] * 100
                fig_r.add_trace(go.Scatter(x=s.index, y=s, name="KOSPI200 (시작=100)",
                                           line=dict(color=NAVY, width=2.2)), 1, 1)
            flow_summary7, flow_df7 = ({}, pd.DataFrame())
            if kodex is not None and not kodex.empty:
                s2 = kodex["Close"] / kodex["Close"].iloc[0] * 100
                fig_r.add_trace(go.Scatter(x=s2.index, y=s2, name="KODEX200 (시작=100)",
                                           line=dict(color=GOLD, width=1.8)), 1, 1)
                flow_summary7, flow_df7 = flow_indicators(kodex)
                if not flow_df7.empty:
                    obv = flow_df7["OBV"]
                    obv_n = obv / obv.abs().max() * 100 if obv.abs().max() else obv
                    fig_r.add_trace(go.Scatter(x=flow_df7.index, y=obv_n, name="KODEX200 OBV (정규화)",
                                               line=dict(color=TEAL, width=1.8)), 2, 1)
                    fig_r.add_trace(go.Scatter(x=flow_df7.index, y=flow_df7["CMF20"] * 100,
                                               name="CMF20 ×100", line=dict(color=UP, width=1.4)), 2, 1)
                    fig_r.add_hline(y=0, line_color="#B9BEC7", row=2, col=1)
            _t7_log_ok = all(log_scale_eligible(d["Close"]) for d in (ks200, kodex)
                             if d is not None and not d.empty)
            if log_toggle("t7_index_log", "📐 지수 패널 로그 스케일 (Y축)",
                          disabled=not _t7_log_ok) and _t7_log_ok:
                apply_log_scale(fig_r, rows=[1])
            st.plotly_chart(style_fig(fig_r, height=600, title="KOSPI200 실제 지수 · KODEX200 수급 프록시"),
                            width="stretch")
            st.caption("로그 토글은 지수(시작=100) 패널에만 적용됩니다. 아래 OBV 정규화·CMF는 음수가 될 수 있어 선형 축을 유지합니다.")
            _asof7 = []
            if ks200 is not None and not ks200.empty:
                _asof7.append(f"KOSPI200 {asof_label(ks200.index[-1])}")
            if kodex is not None and not kodex.empty:
                _asof7.append(f"KODEX200 {asof_label(kodex.index[-1])}")
            if _asof7:
                st.caption(" · ".join(_asof7) + f" · 조회 {now_kst_str()} KST")
            if flow_summary7:
                def _f7(v, fmt="{:.2f}"):
                    return "—" if v is None or (isinstance(v, float) and np.isnan(v)) else fmt.format(v)
                metric_row([
                    ("KODEX200 OBV 20일 변화", _f7(flow_summary7["OBV_20일변화(평균거래량배)"], "{:+.1f}배")),
                    ("MFI (14일)", _f7(flow_summary7["MFI14"], "{:.0f}")),
                    ("CMF (20일)", _f7(flow_summary7["CMF20"], "{:+.3f}")),
                    ("거래량 급증률 RVOL", _f7(flow_summary7["RVOL"], "{:.2f}배")),
                    ("VWAP 괴리율", _f7(flow_summary7["VWAP괴리(%)"], "{:+.2f}%")),
                ], per_row=3)
                st.caption("해석: OBV·CMF가 오르면 거래량이 상승 쪽에 실리고 있다는 프록시 신호입니다. "
                           f"투자자별 실제 순매수와는 다를 수 있습니다. (KODEX200 {asof_label(kodex.index[-1])})")
            # 실제 베이시스 프록시: KODEX200 가격 vs 지수 괴리 (단순 참고용)
            if ks200 is not None and not ks200.empty and kodex is not None and not kodex.empty:
                joined = pd.concat([ks200["Close"].rename("지수"), kodex["Close"].rename("ETF")],
                                   axis=1).dropna()
                if len(joined) > 30:
                    ratio = joined["ETF"] / joined["지수"]
                    z = zscore_percentile(ratio)
                    if z:
                        st.markdown(
                            f'<div class="insight">KODEX200/지수 가격 비율의 최근 1년 백분위는 '
                            f'<b>{z["percentile"]:.0f}%</b> (z-score {z["z"]:+.2f})입니다. '
                            'ETF가 지수 대비 평소보다 비싸게/싸게 거래되는지를 보는 참고 지표이며, '
                            f'선물 베이시스와는 다릅니다. <span style="color:#5B6472;font-size:12px">'
                            f'({asof_label(joined.index[-1])})</span></div>', unsafe_allow_html=True)

    if show_sim:
        with st.expander("시뮬레이션 — 가상 데이터 (실제 투자자별 포지션 아님)", expanded=True):
            st.warning("아래 숫자는 형태를 보여주기 위한 가상 시뮬레이션입니다. 실제 KRX 투자자별 포지션이 아니므로 투자 판단에 사용하지 마세요.")
            sim_start = st.date_input("시뮬레이션 시작일", value=pd.Timestamp.now() - pd.Timedelta(days=90), key="t7_sim_start")
            sim_end = st.date_input("시뮬레이션 종료일", value=pd.Timestamp.now(), key="t7_sim_end")
            date_range = pd.date_range(start=sim_start, end=sim_end, freq="B")
            if len(date_range) > 1:
                np.random.seed(42)
                base_kospi = np.linspace(372.50, 395.20, len(date_range)) + np.random.normal(0, 2, len(date_range))
                f_deriv = (base_kospi - 370) * 0.18 + np.random.normal(0, 0.2, len(date_range))
                i_deriv = -f_deriv * 0.65 + np.random.normal(0, 0.1, len(date_range))
                p_deriv = -(f_deriv + i_deriv)
                fig_p = go.Figure()
                fig_p.add_trace(go.Scatter(x=date_range, y=f_deriv, mode="lines",
                                           name="[가상] 외국인 누적 노출액 (조원)", line=dict(color=TEAL, width=2.2)))
                fig_p.add_trace(go.Scatter(x=date_range, y=i_deriv, mode="lines",
                                           name="[가상] 기관 누적 노출액 (조원)", line=dict(color=NAVY2, dash="dash")))
                fig_p.add_trace(go.Scatter(x=date_range, y=p_deriv, mode="lines",
                                           name="[가상] 개인 누적 노출액 (조원)", line=dict(color=UP, dash="dot")))
                st.plotly_chart(style_fig(fig_p, height=460, title="투자자별 누적 노출액 (시뮬레이션)"),
                                width="stretch")
                st.caption("누적 노출액은 음수가 될 수 있어 로그 축을 적용하지 않습니다.")

# ---------------- [탭 8] ETF 왝더독 ----------------
with tab8:
    st.markdown("### 국내 ETF 패시브 자금 추적 (왝더독)")
    st.markdown('<p class="section-note">AUM 500억 이상 · 거래대금 상위 30개 주식형 ETF의 실제 구성내역(PDF)을 전수조사해 패시브 수급이 몰리는 종목을 찾습니다. KRX 연동 특성상 로컬 실행에서 가장 잘 동작합니다.</p>', unsafe_allow_html=True)

    @st.cache_data(ttl=3600, show_spinner=False)
    def fetch_real_krx_etf_data(target_date_str):
        # pykrx 지연 import: 앱 시작 시가 아니라 이 함수가 처음 불릴 때만 불러온다
        global krx_stock
        if krx_stock is None:
            try:
                from pykrx import stock as _krx_stock
                krx_stock = _krx_stock
            except Exception:
                return pd.DataFrame(), pd.DataFrame()
        try:
            df_cap = krx_stock.get_etf_ticker_market_cap(target_date_str)
            df_price = krx_stock.get_etf_ticker_price_juga(target_date_str, target_date_str)
            if df_cap.empty or df_price.empty:
                return pd.DataFrame(), pd.DataFrame()
            df_merge = pd.merge(df_cap, df_price[["거래대금"]], left_index=True, right_index=True, how="inner")
            aum_col = "순자산총액" if "순자산총액" in df_merge.columns else "시가총액"
            df_filtered = df_merge[df_merge[aum_col] >= 50_000_000_000]
            df_top30 = df_filtered.sort_values(by="거래대금", ascending=False).head(30)
            rows = []
            for etf_ticker, row in df_top30.iterrows():
                df_pdf = krx_stock.get_etf_portfolio_deposit_file(etf_ticker, target_date_str)
                if df_pdf is not None and not df_pdf.empty and "비중" in df_pdf.columns:
                    for stock_ticker, pdf_row in df_pdf.iterrows():
                        weight = pdf_row["비중"]
                        if weight > 0:
                            rows.append({
                                "ETF티커": etf_ticker, "ETF명": row["종목명"], "ETF_AUM": row[aum_col],
                                "종목티커": stock_ticker,
                                "종목명": "",
                                "편입비중(%)": weight,
                                "실질유입액(억원)": row[aum_col] * (weight / 100.0) / 100_000_000,
                            })
            # 종목명은 실제로 편입된 종목에 대해서만 조회한다. 예전 코드는
            # 전 종목 목록을 받아 이름까지 전수 조회(수천 번 호출)해
            # 이 함수가 매번 느렸고, 날짜를 8번 탐색하면 그만큼 반복됐다.
            for t in {r["종목티커"] for r in rows}:
                try:
                    nm = krx_stock.get_market_ticker_name(t)
                except Exception:
                    nm = f"미분류({t})"
                for r in rows:
                    if r["종목티커"] == t:
                        r["종목명"] = nm
            return pd.DataFrame(rows), df_top30
        except Exception:
            return pd.DataFrame(), pd.DataFrame()

    default_date = kst_today() - datetime.timedelta(days=1)  # 서버 UTC 날짜 아님
    if default_date.weekday() >= 5:
        default_date -= datetime.timedelta(days=default_date.weekday() - 4)
    e_date = st.date_input("수급 추적 기준일자", value=default_date)
    # KRX 구성내역 조회는 ETF 30개+전 종목 PDF를 조회해 첫 로딩이 무겁고,
    # Cloud에서는 차단돼 날짜를 8번 탐색하느라 더 느렸다. 예전에는 탭을
    # 열지도 않았는데 매번 자동 실행됐다. 버튼을 눌러야 실행하고,
    # 결과는 1시간 캐시돼 다음 로딩은 바로 표시된다.
    _t8_b1, _t8_b2, _t8_b3 = st.columns(3)
    with _t8_b1:
        if st.button("KRX ETF 구성내역 조회", type="primary", key="t8_run_btn"):
            st.session_state["t8_run"] = True
    with _t8_b2:
        # 네이버 ETF 실데이터: KRX가 막힌 클라우드에서도 순유입·구성종목
        # 상위 10개를 실데이터로 볼 수 있다(프록시가 아님).
        if st.button("네이버 ETF 실데이터 보기", key="t8_naver_btn"):
            st.session_state["t8_naver"] = True
    with _t8_b3:
        # KRX가 막힌 환경에서는 실패를 기다린 뒤에야 프록시를 볼 수 있었다.
        # 프록시만 바로 보는 경로를 따로 둔다(자동 실행은 안 해 로딩 유지).
        if st.button("ETF 수급 프록시 바로 보기", key="t8_proxy_btn"):
            st.session_state["t8_proxy"] = True
    if st.session_state.get("t8_naver"):
        st.markdown("#### 국내 ETF 실데이터 (네이버 금융)")
        st.markdown('<p class="section-note">주요 국내 ETF 7개의 순자산총액·NAV 괴리율·'
                    '누적 순유입과 상위 구성종목을 네이버 금융 실데이터로 봅니다. '
                    '가격·거래량 프록시가 아닙니다.</p>', unsafe_allow_html=True)
        _naver_etf_codes = ("069500", "102110", "229200", "091160",
                            "305720", "132030", "261240")
        with st.spinner("네이버 ETF 실데이터 조회 중... (병렬 조회)"):
            _etf_df, _hold_df, _etf_failed = fetch_naver_etf_analysis(
                _naver_etf_codes)
        if _etf_df.empty:
            st.warning("네이버 ETF 실데이터를 가져오지 못했습니다. "
                       "프록시로 대신 채우지 않습니다. 잠시 후 다시 시도해 주세요.")
        else:
            if _etf_failed:
                st.warning(f"일부 ETF 조회 실패({', '.join(_etf_failed)}) — "
                           "성공한 ETF만 표시합니다.")
            st.dataframe(naver_etf_display_frame(_etf_df), width="stretch", hide_index=True)
            _inflow_1m = _etf_df.dropna(subset=["순유입 1개월(억원)"])
            if not _inflow_1m.empty:
                _best = _inflow_1m.loc[_inflow_1m["순유입 1개월(억원)"].idxmax()]
                _worst = _inflow_1m.loc[_inflow_1m["순유입 1개월(억원)"].idxmin()]
                st.markdown(
                    f"- 최근 1개월 순유입이 가장 큰 ETF: **{_best['ETF']}** "
                    f"({_best['순유입 1개월(억원)']:+,.0f}억원)\n"
                    f"- 가장 작은(유출) ETF: **{_worst['ETF']}** "
                    f"({_worst['순유입 1개월(억원)']:+,.0f}억원)")
            _asof = _etf_df["기준일"].dropna().iloc[0] if _etf_df["기준일"].notna().any() else "미상"
            st.caption(f"출처: 네이버 금융 ETF 분석(etfAnalysis) · 기준일 {_asof} · "
                       f"조회 {now_kst_str()} KST(1시간 캐시). 순유입은 네이버 집계 누적값이며, "
                       "괴리율은 시장가와 NAV의 차이입니다. — 표시는 결측(0 아님)입니다.")
            download_csv(_etf_df, "📥 ETF 실데이터 CSV", "etf_naver_real.csv")
            if not _hold_df.empty:
                st.markdown("#### 상위 구성종목 합산 (ETF 7개, 각 상위 10개 기준)")
                st.dataframe(naver_etf_display_frame(_hold_df.head(20)), width="stretch", hide_index=True)
                st.caption("추정 보유액 = ETF 순자산총액 × 편입비중. 네이버가 공개하는 "
                           "각 ETF 상위 10개 구성종목만 합산한 값이라 전수 구성내역(KRX PDF)과 "
                           "다르며, 실제 보유액보다 작게 나올 수 있습니다. 현금·선물 항목은 제외했습니다.")
                download_csv(_hold_df, "📥 구성종목 합산 CSV", "etf_naver_holdings.csv")
        st.markdown("---")
    df_pdf_master, df_top30_master = pd.DataFrame(), pd.DataFrame()
    used_date = None
    if st.session_state.get("t8_run"):
        # 기준일에 정산 데이터가 없으면 최근 영업일로 최대 7일 자동 후퇴 탐색
        with st.spinner("KRX ETF 구성내역 조회 중... (없으면 최근 영업일로 자동 탐색)"):
            for back in range(0, 8):
                cand = e_date - datetime.timedelta(days=back)
                if cand.weekday() >= 5:
                    continue
                df_try, top_try = fetch_real_krx_etf_data(cand.strftime("%Y%m%d"))
                if not df_try.empty:
                    df_pdf_master, df_top30_master, used_date = df_try, top_try, cand
                    break
        if used_date is not None and used_date != e_date:
            st.info(f"{e_date} 데이터가 없어 가장 최근 영업일인 {used_date} 기준으로 표시합니다.")
    elif not st.session_state.get("t8_proxy"):
        st.info("KRX 구성내역 조회는 ETF 30개와 전 종목 PDF를 조회해 첫 로딩이 깁니다. "
                "위 버튼을 누르면 실행하고, 이후 1시간은 캐시로 바로 표시됩니다. "
                "KRX가 막힌 환경이면 '네이버 ETF 실데이터 보기'로 순유입·구성종목 실데이터를, "
                "'ETF 수급 프록시 바로 보기'로 가격·거래량 프록시를 볼 수 있습니다.")

    if not st.session_state.get("t8_run") and not st.session_state.get("t8_proxy"):
        pass
    elif df_pdf_master.empty:
        if st.session_state.get("t8_run"):
            st.warning("KRX 구성내역을 가져오지 못했습니다. 해외 서버(Streamlit Cloud)에서 KRX 접속이 "
                       "차단되거나 정산이 지연될 때 자주 발생합니다. 아래는 Yahoo 기반 국내 ETF 프록시 화면입니다.")
        # --- 폴백: yfinance 기반 국내 ETF 수급 프록시 ---
        st.markdown("#### 국내 ETF 수급 프록시 (폴백)")
        st.markdown('<p class="section-note">KRX 구성내역 대신 주요 국내 ETF의 가격·거래량으로 본 프록시입니다. '
                    '실제 패시브 편입 비중과는 다릅니다.</p>', unsafe_allow_html=True)
        fallback_etfs = [
            ("069500.KS", "KODEX 200"), ("102110.KS", "TIGER 200"),
            ("229200.KS", "KODEX 코스닥150"), ("091160.KS", "KODEX 반도체"),
            ("305720.KS", "KODEX 2차전지산업"), ("132030.KS", "KODEX 골드선물(H)"),
            ("261240.KS", "KODEX 미국달러선물"),
        ]
        fb_prices = {}
        with st.spinner("국내 ETF 프록시 조회 중... (병렬 조회)"):
            # 7개 ETF를 순차 조회하면 7배가 걸린다. 병렬로 한 번에 받는다.
            fb_start = pd.Timestamp.now() - pd.Timedelta(days=365)
            with ThreadPoolExecutor(max_workers=7) as ex:
                fb_futs = {ex.submit(fetch_data, tk, fb_start): (tk, nm)
                           for tk, nm in fallback_etfs}
                fb_data = {}
                for fut in as_completed(fb_futs):
                    try:
                        d = fut.result()
                    except Exception:
                        d = None
                    if d is not None and not d.empty:
                        fb_data[fb_futs[fut]] = d
            fb_prices = {nm: d["Close"] for (_tk, nm), d in fb_data.items()}
            fb_table = etf_proxy_table(fb_data)
        if not fb_table.empty:
            st.dataframe(fb_table, width="stretch", hide_index=True)
            _strong, _weak = fb_table.iloc[0], fb_table.iloc[-1]
            st.markdown(
                f"- 프록시 수급이 가장 강한 ETF: **{_strong['ETF']}** "
                f"({_strong['수급점수(-5~+5)']:+.0f}점, {_strong['판정']}; {_strong['근거']})\n"
                f"- 가장 약한 ETF: **{_weak['ETF']}** "
                f"({_weak['수급점수(-5~+5)']:+.0f}점, {_weak['판정']}; {_weak['근거']})")
            st.caption("수급점수는 CMF·OBV·MFI를 합친 가격·거래량 프록시(-5~+5)이고, "
                       "상대수익이 양수면 KODEX 200보다 강했다는 뜻입니다. "
                       "실제 패시브 자금 유입액이나 편입 비중이 아닙니다. "
                       f"ETF 가격 {frame_asof_label(pd.DataFrame(fb_prices))} · 조회 {now_kst_str()} KST")
            download_csv(fb_table, "📥 ETF 수급 프록시 CSV", "etf_flow_proxy.csv")
            fb_df = pd.DataFrame(fb_prices).ffill().dropna(how="all")
            if not fb_df.empty:
                norm_fb = fb_df / fb_df.iloc[0] * 100
                f_fb = go.Figure()
                for i, col in enumerate(norm_fb.columns):
                    f_fb.add_trace(go.Scatter(x=norm_fb.index, y=norm_fb[col], name=col,
                                              line=dict(color=PALETTE[i % len(PALETTE)], width=1.8)))
                _t8_log_ok = log_scale_eligible(norm_fb.values.ravel())
                if log_toggle("t8_etf_log", disabled=not _t8_log_ok) and _t8_log_ok:
                    apply_log_scale(f_fb)
                st.plotly_chart(style_fig(f_fb, height=440, title="국내 ETF 정규화 가격 (시작=100, 최근 1년)"),
                                width="stretch")
        else:
            st.error("폴백 ETF 데이터도 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
    else:
        st.caption(f"KRX 구성내역 {asof_label(used_date, kind='결정값')} · 조회 {now_kst_str()} KST")
        metric_row([
            ("분석 ETF 수", f"{df_pdf_master['ETF명'].nunique()}개"),
            ("추적 종목 수", f"{df_pdf_master['종목명'].nunique()}개"),
            ("상위 30 ETF 총 실질유입 추정", f"{df_pdf_master['실질유입액(억원)'].sum():,.0f} 억원"),
        ], per_row=3)

        st.markdown("#### 당일 상위 30개 대형 ETF가 가장 많이 담은 종목 Top 30")
        df_ranked = (df_pdf_master.groupby("종목명")
                     .agg(총유입액=("실질유입액(억원)", "sum"), 보유ETF개수=("ETF명", "count"), 평균편입비중=("편입비중(%)", "mean"))
                     .reset_index().sort_values(by="총유입액", ascending=False).head(30))
        df_ranked.insert(0, "순위", range(1, len(df_ranked) + 1))
        col_t1, col_t2 = st.columns([3, 2])
        with col_t1:
            st.dataframe(df_ranked.style.format({"총유입액": "{:,.1f} 억 원", "평균편입비중": "{:.2f} %"}),
                         width="stretch", height=450)
        with col_t2:
            fig_bar = px.bar(df_ranked.head(10), x="총유입액", y="종목명", orientation="h",
                             color="총유입액", color_continuous_scale="Tealgrn",
                             title="실질 패시브 자금 유입 Top 10")
            fig_bar.update_layout(yaxis={"categoryorder": "total ascending"}, showlegend=False)
            st.plotly_chart(style_fig(fig_bar, height=450), width="stretch")
            st.caption("막대 차트는 로그 축에서 막대 길이가 왜곡돼 로그 토글을 달지 않았습니다.")
        download_csv(df_ranked, "📥 패시브 수급 랭킹 CSV", "etf_passive_ranking.csv")

        st.markdown("---")
        st.markdown("#### 개별 종목 패시브 방어력 역추적")
        col_r1, col_r2 = st.columns([2, 3])
        with col_r1:
            search_name = st.text_input("종목명 입력", "SK하이닉스")
            df_held = df_pdf_master[df_pdf_master["종목명"] == search_name].sort_values(by="ETF_AUM", ascending=False)
            if df_held.empty:
                st.warning(f"상위 30개 ETF 중 '{search_name}'을(를) 담은 펀드가 없습니다.")
            else:
                st.success(f"'{search_name}'은(는) 상위 30개 ETF 중 {len(df_held)}개 바스켓에 담겨 있습니다.")
                st.dataframe(df_held[["ETF명", "편입비중(%)", "실질유입액(억원)"]].style.format(
                    {"편입비중(%)": "{:.2f} %", "실질유입액(억원)": "{:,.1f} 억"}), width="stretch")
        with col_r2:
            if not df_held.empty:
                selected_etf = st.selectbox("구성내역을 볼 ETF", df_held["ETF명"].tolist())
                df_pie_raw = df_pdf_master[df_pdf_master["ETF명"] == selected_etf].sort_values(by="편입비중(%)", ascending=False)
                with st.expander(f"[{selected_etf}] 구성 품목 비중", expanded=True):
                    fig_pie = px.pie(df_pie_raw.head(12), values="편입비중(%)", names="종목명", hole=0.35,
                                     color_discrete_sequence=PALETTE + px.colors.qualitative.Pastel)
                    fig_pie.update_traces(textposition="inside", textinfo="percent",
                                          textfont=dict(size=10))
                    fig_pie.update_layout(showlegend=True, margin=dict(t=30, b=70, l=10, r=10))
                    st.plotly_chart(style_fig(fig_pie, height=400), width="stretch")
                    st.caption("원형 차트라 로그 축이 없습니다.")

# ---------------- [탭 9] 데일리 브리핑 ----------------
with tab9:
    st.markdown("### 📅 데일리 브리핑 — 오늘 시장과 추천 종목 한눈에")
    st.markdown('<p class="section-note">버튼을 눌러야 조회가 시작됩니다. 결과는 1시간 캐시돼 '
                '다시 열 때는 바로 뜹니다. 추천은 규칙 기반 점수(모멘텀·수급·밸류에이션·레짐 적합)이며, '
                '투자 권유가 아닙니다.</p>', unsafe_allow_html=True)
    if st.button("데일리 불러오기", type="primary", key="t9_run"):
        st.session_state["daily_run"] = True
    if not st.session_state.get("daily_run"):
        st.info("오늘 시장 지수, 매크로 레짐 한 줄 요약, 규칙 기반 추천 종목(미국·한국 각 상위 5개, 총 10개), "
                "급등·급락 종목을 한 화면에 모읍니다. '데일리 불러오기'를 눌러 주세요.")
    else:
        with st.spinner("데일리 자료 조회 중... (지수·레짐·추천 종목 병렬 조회)"):
            brief = fetch_daily_briefing(BACKTEST_CACHE_VERSION)
        _elapsed = brief.get("elapsed_sec")
        _timing_txt = format_section_timings(brief.get("timings", {}))
        st.caption(f"조회 시각 {brief['fetched_at']} KST · 지수 {brief.get('index_asof', '기준일 미상')} · "
                   + (f"조회 소요 {_elapsed:.0f}초(1시간 캐시) · " if _elapsed else "")
                   + (f"구간별: {_timing_txt} · " if _timing_txt else "")
                   + (lambda c: (f"info(1차 상위 후보) 성공 {c['ok']}/{c['total']}"
                                 f"(Fwd PER {c['fwd_per']}·ROE {c['roe']}"
                                 + (f"·네이버 보완 {c['naver']}" if c["naver"] else "")
                                 + (f"·만료 캐시 {c.get('stale', 0)}" if c.get("stale") else "")
                                 + (f"·실패 재시도 {brief.get('info_retried', 0)}종목"
                                    f" 중 {brief.get('info_recovered', 0)}종목 복구"
                                    if brief.get("info_retried") else "")
                                 + (f"·최종 실패 {len(brief['info_failed'])}종목"
                                    f"({', '.join(brief['info_failed'][:5])}"
                                    + (f" 외 {len(brief['info_failed']) - 5}종목"
                                       if len(brief['info_failed']) > 5
                                       else "")
                                    + ")"
                                    if brief.get("info_failed") else "")
                                 + ") · ") if c else "")(brief.get("info_coverage"))
                   + f"야후 일괄 조회 청크 {YAHOO_BULK_CHUNK_SIZE}개·동시 최대 "
                   + f"{YAHOO_BULK_MAX_CONCURRENT}개 제한 · "
                   + "밸류에이션 info 성공 행은 24시간 캐시(실패 시 만료 캐시를 기준일 표시와 함께 재사용), FRED 금리·스프레드·WTI 현물가는 최대 6시간 캐시"
                   + "(한국 종목은 네이버 금융, 해외 종목 야후 info 실패 시 네이버 해외주식 재무 최근 연도 열로 보완·ROE는 PBR/PER 계산) · "
                   + "출처: Yahoo Finance · FinanceDataReader(FRED) · 수급 지표는 가격·거래량 기반 프록시")
        # 1) 글로벌 마감 카드 (2026-12-23 개편: 밝은 카드형)
        st.markdown("#### 🌐 글로벌 마감")
        st.caption(f"지수 {brief.get('index_asof', '기준일 미상')} · 카드마다 기준일을 적었습니다 — "
                   "미국 지수는 한국보다 하루 전 종가일 수 있습니다. "
                   "WTI·브렌트·금은 선물 종가, 미 10년물은 FRED 결정값 기준입니다. "
                   "출처: Yahoo Finance · FinanceDataReader(FRED)")
        render_market_cards(brief.get("global_primary"), primary=True)
        render_market_cards(brief.get("global_secondary"))
        # 1-1) 시가총액 상위 카드
        st.markdown("#### 💰 시가총액 상위")
        st.caption(f"유니버스 스냅샷({UNIVERSE_SNAPSHOT_DATE} 순위) 앞쪽 {MCAP_CARD_N}종목의 "
                   "현재 시가총액 순으로 정렬했습니다. 시총은 Yahoo info(해외 달러·국내 원화, "
                   "성공 행 24시간 캐시·실패 시 네이버 금융/해외주식 재무로 보완), "
                   "등락률은 카드의 가격 기준일 종가 전일 대비입니다. "
                   "스냅샷 밖 종목이 순위에 새로 들어왔으면 반영되지 않습니다.")
        st.markdown("##### 🇺🇸 해외 (미국 상장)")
        render_mcap_cards(brief.get("mcap_us"), "미국")
        st.markdown("##### 🇰🇷 국내")
        render_mcap_cards(brief.get("mcap_kr"), "한국")
        # 1-2) 美 섹터·테마 ETF 등락 바
        st.markdown("#### 🇺🇸 美 섹터·테마 ETF")
        st.caption(f"전일 대비 등락률 정렬 · {brief.get('sector_etf_asof', '기준일 미상')} · "
                   "바 길이는 최대 등락률 대비 상대 크기입니다. 출처: Yahoo Finance 종가")
        render_sector_etf_bars(brief.get("sector_etf_rows"))
        # 1-3) 규칙형 특징주 카드: 가격·거래량 규칙 분류만 표시한다.
        # 뉴스 이유와 확정/기대/주의 같은 해석 라벨은 출처를 확인할 수
        # 없어 넣지 않는다.
        st.markdown("#### ⭐ 오늘의 특징주 — 규칙 분류")
        st.caption(f"추천 유니버스(국내·해외 각 100종목) 전일 대비 등락률·"
                   f"RVOL(당일 거래량/최근 20일 평균)·최근 120거래일 고점 "
                   f"근접 여부만으로 분류했습니다. {FEATURED_REASON_NOTE}. "
                   "급등·급락 라벨은 절댓값 2% 이상, 거래량 동반은 RVOL "
                   "1.5배 이상, 거래량 없음은 3% 이상 움직였는데 RVOL "
                   "1배 미만인 경우입니다. 출처: Yahoo Finance 종가·거래량")
        _featured = brief.get("featured") or {"up": [], "down": []}
        st.markdown("##### 🔺 상승 특징주")
        render_featured_cards(
            _featured.get("up"),
            "규칙에 걸린 상승 특징주가 없습니다.")
        st.markdown("##### 🔻 하락 특징주")
        render_featured_cards(
            _featured.get("down"),
            "규칙에 걸린 하락 특징주가 없습니다.")
        # 2) 오늘의 레짐 한 줄 요약 (탭2와 같은 계산 재사용)
        st.markdown("#### 오늘의 레짐 한 줄 요약")
        rs = brief["regime_score"]
        if rs is None:
            st.warning("레짐 점수를 계산하지 못했습니다.")
        else:
            # 한 줄 div에 긴 문장을 넣으면 화면에서 잘려 보였다. 줄을 나눠 표시한다.
            st.markdown(f"**오늘 매크로 레짐 점수는 {rs:.1f}점 — {brief['regime_label']}**입니다.")
            st.markdown("50이 중립, 높을수록 Risk-On, 낮을수록 Risk-Off입니다.")
            if brief["regime_top"]:
                top_txt = " · ".join(f"{lab}(기여 {c:+.2f}, z {z:+.2f})"
                                     for lab, c, z in brief["regime_top"])
                st.markdown(f"가장 크게 작용한 요인: {top_txt}")
            st.caption(f"레짐 팩터 {brief.get('regime_asof', '기준일 미상')} · "
                       "자세한 팩터별 기여도와 히스토리는 글로벌 비교 탭에서 확인하세요.")
        # 3) 추천 종목 종합 상위 — 데일리에서는 시장별 3개만 간추려 보여준다.
        #    전략별 전체 추천·백테스트는 추천종목 탭에 있다.
        st.markdown("#### 오늘의 추천 종목 — 종합 점수 상위 (간추림)")
        st.markdown("점수 = 모멘텀(30) + 수급(30) + 밸류에이션(20) + 레짐 적합(20).")
        st.markdown("Risk-Off 국면이면 저변동성·배당에, Risk-On 국면이면 모멘텀에 가점을 줍니다.")
        st.caption(f"추천 종목 가격 {brief.get('picks_asof', '기준일 미상')} · "
                   "각 종목의 근거·주의를 표 아래 목록에서도 확인하세요. 추천은 투자 자문이 아닙니다.")
        st.caption(brief.get("universe_basis") or universe_basis_caption())
        st.caption("표의 — 표시는 결측(0 아님)입니다. 예: 자기자본이 음수인 "
                   "종목은 ROE가 의미 없어 비워 둡니다.")
        st.caption("밸류에이션(Fwd PER·ROE)은 조회 속도를 위해 1차 점수"
                   "(모멘텀+수급+레짐) 시장별 상위 30개 후보에만 조회해 "
                   "반영합니다. 1차 순위가 낮아 제외된 종목은 밸류에이션 "
                   "점수를 받을 기회가 없다는 한계가 있습니다.")
        show_cols = ["종목", "데일리 점수", "1개월(%)", "3개월(%)", "MFI", "CMF",
                     "RVOL", "Fwd PER", "ROE(%)"]
        for market, _dfp_all in [("🇺🇸 미국", brief["picks_us"]), ("🇰🇷 한국", brief["picks_kr"])]:
            dfp = _dfp_all.head(3) if _dfp_all is not None else _dfp_all
            st.markdown(f"##### {market} 상위 3개 (종합 상위 5개 중)")
            if dfp is None or dfp.empty:
                st.info("추천 종목을 계산하지 못했습니다. 조회 실패 목록을 확인해 주세요.")
            else:
                _cols = (["종목", "회사명"] + show_cols[1:]
                         if "회사명" in dfp.columns
                         and market.startswith("🇺🇸") else show_cols)
                st.dataframe(daily_picks_display_frame(dfp[_cols]),
                             width="stretch", hide_index=True)
                # 근거·주의는 표 열로만 두면 가로로 밀려 안 보였다. 목록으로 따로 표시한다.
                for _, r in dfp.iterrows():
                    st.markdown(f"- **{r['종목']}** ({r['데일리 점수']}점): {r['근거']}"
                                + (f"  \n  ⚠️ 주의: {r['주의']}" if r["주의"] != "—" else ""))
        # 3-0) 한국 추천 종목 실수급 교차확인 (네이버 실데이터)
        st.markdown("##### 🇰🇷 한국 추천 종목 실수급 교차확인 (네이버 금융 실데이터)")
        st.markdown("위 추천 점수의 수급은 가격·거래량 프록시입니다. 아래는 네이버 금융이 "
                    "집계한 외국인·기관 실제 순매수(최근 5거래일)로, 추천 방향과 "
                    "같은지 대조하는 표입니다. 금액은 순매수 주식수 × 그날 종가로 "
                    "추정한 값이라 실제 체결금액과 다를 수 있습니다.")
        _kr_flow = brief.get("kr_flow_check")
        if _kr_flow is None or _kr_flow.empty:
            st.info("한국 추천 종목의 실수급을 조회하지 못했습니다. "
                    "글로벌 비교 탭의 투자자별 수급 조회로 따로 확인해 주세요.")
        else:
            st.dataframe(_kr_flow.round(1), width="stretch", hide_index=True)
            for _, r in _kr_flow.iterrows():
                st.markdown(f"- **{r['종목']}**: {r['교차확인']} "
                            f"({r['판정(최근5일)']}, 기준일 {r['기준일']})")
            if brief.get("kr_flow_failed"):
                st.caption("실수급 조회 실패로 제외된 종목: "
                           + ", ".join(brief["kr_flow_failed"]))
            st.caption("출처: 네이버 금융 투자자별 매매동향 (금액은 종가 기준 추정) · "
                       "미국 종목은 해당 실데이터가 없어 교차확인 대상이 아닙니다.")
            download_csv(_kr_flow, "📥 한국 추천 실수급 교차확인 CSV",
                         "daily_kr_flow_check.csv")
        # 3-1) 전략별 추천 요약 — 데일리에서는 전략별 1위만 간추려 보여준다.
        #    전략별 전체 추천(국내·해외 각 5개)·백테스트 상세는 추천종목 탭.
        st.markdown("#### 🎯 전략별 추천 요약 — 전략별 1위")
        st.markdown(f"전략 {len(STRATEGY_DEFS)}개"
                    f"({'·'.join(STRATEGY_NAMES)}), 선정 horizon은 "
                    f"{STRATEGY_HORIZON}입니다. 자세한 전략별 추천·백테스트는 "
                    "**🎯 추천종목 탭**에서 확인하세요.")
        _sum_rows = []
        for _sdef in STRATEGY_DEFS:
            _b = (brief.get("buckets") or {}).get(_sdef["이름"], {})
            _picks_b = _b.get("picks")
            def _leader(_mkt):
                if _picks_b is None or _picks_b.empty:
                    return "—"
                _hit = _picks_b[_picks_b["시장"] == _mkt]
                if _hit.empty:
                    return "—"
                _r = _hit.iloc[0]
                return f"{_r['종목']} ({_r['버킷 점수']}점)"
            _bt = _b.get("backtest")
            _bt_txt = (f"{backtest_state_label('not_run')} — "
                       "추천종목 탭에서 불러오기"
                       if _sdef["이름"] in (brief.get("backtest_pending") or [])
                       else "추천 계산 실패")
            if _bt is not None:
                _stt = _bt.get("stats") or {}
                _bt_txt = (f"누적 {pct(_stt.get('total_return'))} · "
                           f"승률 {_stt.get('기간 승률(%)', float('nan')):.0f}%"
                           if _stt.get("기간 승률(%)") is not None
                           and not np.isnan(_stt.get("기간 승률(%)", np.nan))
                           else f"누적 {pct(_stt.get('total_return'))}")
            _sum_rows.append({"전략": _sdef["이름"],
                              "🇺🇸 미국 1위": _leader("미국"),
                              "🇰🇷 한국 1위": _leader("한국"),
                              "백테스트(2주 간격, 10년)": _bt_txt})
        st.dataframe(pd.DataFrame(_sum_rows), width="stretch", hide_index=True)
        st.caption("백테스트는 같은 규칙으로 2주 간격 리밸런싱·동일비중 상위 5종목 "
                   "10년 시뮬레이션이며 거래비용·세금 미반영입니다. "
                   + PIT_UNIVERSE_CAPTION
                   + " 데일리 조회 속도와 info 성공률을 지키기 "
                   "위해 데일리 탭에서는 10년 백테스트를 자동 계산하지 "
                   "않습니다. '아직 계산 안 함'이면 추천종목 탭에서 "
                   "불러와 확인하세요(이미 계산된 결과는 여기에 표시됩니다).")
        # 3-2) 연금계좌용 국내상장 ETF — 주식 추천과 섞지 않는 별도 섹션
        st.markdown("#### 🏦 연금계좌용 국내상장 ETF 추천 — 전략별 버킷")
        st.markdown("위 주식 추천과는 완전히 분리된 섹션입니다. 국내상장 ETF만으로 "
                    "같은 3개 방법론(기술적/시황/매크로)으로 버킷마다 상위 5개를 "
                    "뽑습니다. 해외상장 ETF와 레버리지·인버스 ETF는 연금계좌 "
                    "목적에 맞지 않아 유니버스에서 제외했습니다.")
        _etf_asset_counts = {}
        for _n, _c, _a in PENSION_ETF_UNIVERSE:
            _etf_asset_counts[_a] = _etf_asset_counts.get(_a, 0) + 1
        st.caption(f"유니버스 국내상장 ETF {len(PENSION_ETF_UNIVERSE)}개 "
                   f"({', '.join(f'{a} {n}개' for a, n in _etf_asset_counts.items())}) · "
                   f"ETF 가격 {brief.get('etf_asof', '기준일 미상')} · "
                   "출처: Yahoo Finance 가격·거래량 (수급은 프록시) · "
                   "계좌 종류(연금저축/IRP)에 따라 위험자산 한도·매수 가능 "
                   "범위가 다를 수 있어 실제 계좌에서 확인이 필요합니다. "
                   "추천은 투자 자문이 아닙니다.")
        etf_buckets = brief.get("etf_buckets", {})
        if not etf_buckets:
            st.info("연금 ETF 버킷 데이터를 계산하지 못했습니다. 잠시 후 다시 실행해 주세요.")
        for _ei, (bname, brule) in enumerate([
                ("기술적", "추세·모멘텀·RSI·이평 배열로 고른다. RSI 40~70 적정 구간에 가점."),
                ("시황", "현재 레짐(Risk-On/Off)에 맞는 수급 ETF. CMF·MFI·거래량 급증·OBV + 레짐 적합."),
                ("매크로", "ETF의 매크로 민감도 × 최근 20일 매크로 방향이 맞는 ETF.")]):
            b = etf_buckets.get(bname, {})
            st.markdown(f"##### {bname} ETF 추천 — {b.get('rule', brule)}")
            picks_e = b.get("picks")
            if picks_e is None or picks_e.empty:
                st.info("이 버킷의 ETF 추천을 계산하지 못했습니다.")
            else:
                st.dataframe(picks_e[["ETF", "코드", "자산군", "버킷 점수"]],
                             width="stretch", hide_index=True)
                for _, r in picks_e.iterrows():
                    st.markdown(f"- **{r['ETF']}** ({r['코드']}, {r['자산군']}, "
                                f"{r['버킷 점수']}점): {r['근거']}"
                                + (f"  \n  ⚠️ 주의: {r['주의']}"
                                   if r["주의"] != "—" else ""))
                if b.get("concentration"):
                    st.caption(b["concentration"])
            render_bucket_backtest(
                bname, b.get("backtest"), PENSION_ETF_BENCHMARK_LABEL,
                f"t9_etf_bt_{_ei}",
                "거래비용·세금·슬리피지 미반영, 현재 유니버스 기준이라 "
                "생존 편향 있음, 분배금 재투자 미반영(가격 수익률이라 "
                "분배금이 많은 ETF는 실제보다 낮게 나올 수 있음), "
                "벤치마크 구성 ETF(KODEX 200·종합채권)가 유니버스에도 "
                "포함됨, 과거 성과가 미래 수익을 보장하지 않습니다.")
        if brief.get("etf_failed"):
            st.caption("ETF 가격 조회 실패로 제외된 ETF: "
                       + ", ".join(brief["etf_failed"]))
        _etf_dl = [v.get("picks") for v in etf_buckets.values()
                   if v.get("picks") is not None and not v["picks"].empty]
        if _etf_dl:
            _etf_all = pd.concat(
                [d.assign(버킷=bname) for bname, d in
                 zip([b for b, v in etf_buckets.items()
                      if v.get("picks") is not None and not v["picks"].empty],
                     _etf_dl)], ignore_index=True)
            download_csv(_etf_all, "📥 연금 ETF 버킷 추천 CSV",
                         "pension_etf_picks.csv")
        # 4) 오늘의 급등·급락 (같은 유니버스)
        st.markdown("#### 오늘의 급등 · 급락 (추천 유니버스 국내·해외 각 100종목 기준)")
        mc1, mc2 = st.columns(2)
        with mc1:
            st.markdown("##### 🔺 급등 Top 3")
            if brief["movers_up"] is None or brief["movers_up"].empty:
                st.caption("오늘 상승한 종목이 없습니다")
            else:
                st.dataframe(brief["movers_up"][["종목", "현재값", "전일 대비(%)", "기준일"]].round(2),
                             width="stretch", hide_index=True)
        with mc2:
            st.markdown("##### 🔻 급락 Top 3")
            if brief["movers_down"] is None or brief["movers_down"].empty:
                st.caption("오늘 하락한 종목이 없습니다")
            else:
                st.dataframe(brief["movers_down"][["종목", "현재값", "전일 대비(%)", "기준일"]].round(2),
                             width="stretch", hide_index=True)
        if brief["failed"]:
            with st.expander(f"조회 실패 {len(brief['failed'])}건 (추천에서 제외됨)"):
                st.write(", ".join(brief["failed"]))
                st.caption("해외 서버에서 Yahoo 조회가 간헐적으로 막힐 수 있습니다. "
                           "실패가 많으면 잠시 후 다시 실행해 주세요.")
        _dl = [d for d in (brief["picks_us"], brief["picks_kr"])
               if d is not None and not d.empty]
        download_csv(pd.concat(_dl, ignore_index=True) if _dl else pd.DataFrame(),
                     "📥 데일리 추천 종목 CSV", "daily_picks.csv")

# ---------------- [탭 11] 추천종목 (전략별) ----------------
with tab_picks:
    st.markdown("### 🎯 추천종목 — 전략별 추천 + 백테스트")
    st.markdown('<p class="section-note">전략마다 고르는 이유가 다릅니다. '
                '선정 horizon은 앞으로 2주~1달이고, 백테스트도 같은 규칙으로 '
                '2주 간격 리밸런싱해 검증합니다. 추천은 규칙 기반 점수이며 '
                '투자 권유가 아닙니다.</p>', unsafe_allow_html=True)
    if st.button("추천종목 불러오기", type="primary", key="t_picks_run"):
        st.session_state["daily_run"] = True
    if not st.session_state.get("daily_run"):
        st.info("버튼을 누르면 데일리와 같은 데이터를 조회해(1시간 캐시) "
                "전략별 추천과 백테스트를 보여줍니다.")
    else:
        with st.spinner("전략별 추천·백테스트 조회 중..."):
            brief = fetch_daily_briefing(BACKTEST_CACHE_VERSION)
        st.caption(f"조회 시각 {brief['fetched_at']} KST · 추천 종목 가격 "
                   f"{brief.get('picks_asof', '기준일 미상')} · "
                   f"레짐 {brief.get('regime_score') if brief.get('regime_score') is None else round(brief['regime_score'], 1)}점"
                   f"({brief.get('regime_label', '')}) · 출처: Yahoo Finance · "
                   "FinanceDataReader(FRED) · 수급 지표는 가격·거래량 기반 프록시")
        st.caption(brief.get("universe_basis") or universe_basis_caption())
        buckets = brief.get("buckets", {})
        # 10년 백테스트는 데일리 조회에서 계산하지 않으므로, 아직 없는
        # 전략은 이 탭에서 버튼을 눌렀을 때만 불러온다(6시간 캐시).
        # 상태는 계산 전(not_run)/계산 중(running, 스피너)/완료(done)/
        # 실패(failed)를 구분해 표시하고, 완료되면 안내를 숨긴다.
        _bt_failed = st.session_state.setdefault("picks_bt_failed", [])
        _missing_bt = [_d["이름"] for _d in STRATEGY_DEFS
                       if (buckets.get(_d["이름"]) or {}).get("backtest") is None]
        if _missing_bt:
            _not_run = [_n for _n in _missing_bt if _n not in _bt_failed]
            _failed_now = [_n for _n in _missing_bt if _n in _bt_failed]
            if _not_run:
                st.info(f"10년 백테스트 {backtest_state_label('not_run')}인 "
                        f"전략: {', '.join(_not_run)}. 데일리 조회 속도와 "
                        "info 성공률을 지키기 위해 자동 계산하지 않습니다. "
                        "버튼을 누르면 이 탭에서 계산합니다(최대 6시간 캐시).")
            if _failed_now:
                st.error(f"10년 백테스트 {backtest_state_label('failed')}인 "
                         f"전략: {', '.join(_failed_now)}. 데이터 조회 "
                         "실패일 수 있으니 잠시 후 다시 시도해 주세요.")
            if st.button("10년 백테스트 불러오기", key="t_picks_bt_run"):
                st.session_state["picks_bt_run"] = True
            if st.session_state.get("picks_bt_run"):
                _bt_day = str(kst_today())
                for _nm in list(_missing_bt):
                    try:
                        with st.spinner(
                                f"{_nm} 전략 10년 백테스트 "
                                f"{backtest_state_label('running')}... "
                                "(캐시가 비어 있으면 전략당 수십 초, "
                                "전체 수 분 걸릴 수 있습니다)"):
                            buckets.setdefault(_nm, {})["backtest"] = \
                                compute_bucket_backtest(
                                    _nm, backtest_cache_key(_nm, _bt_day))
                        if _nm in _bt_failed:
                            _bt_failed.remove(_nm)
                    except Exception:
                        buckets.setdefault(_nm, {})["backtest"] = None
                        if _nm not in _bt_failed:
                            _bt_failed.append(_nm)
                st.session_state["picks_bt_run"] = False
                _missing_bt = [_d["이름"] for _d in STRATEGY_DEFS
                               if (buckets.get(_d["이름"]) or {})
                               .get("backtest") is None]
                if not _missing_bt:
                    st.success("10년 백테스트 계산 완료 — 아래 비교표와 "
                               "전략별 상세에 반영됐습니다.")
                else:
                    st.error("일부 전략 백테스트 계산에 실패했습니다: "
                             + ", ".join(_missing_bt)
                             + ". 잠시 후 버튼으로 다시 시도해 주세요.")
        # 전략 비교 요약표
        st.markdown("#### 전략 비교 — 백테스트 요약 (2주 간격 리밸런싱, 10년)")
        _cmp_rows = []
        for _sdef in STRATEGY_DEFS:
            _bt = (buckets.get(_sdef["이름"]) or {}).get("backtest")
            if _bt is None:
                _state = ("failed" if _sdef["이름"] in _bt_failed
                          else "not_run")
                _cmp_rows.append({"전략": _sdef["이름"],
                                  "누적 수익률(10년)":
                                      backtest_state_label(_state)})
                continue
            _stt = _bt.get("stats") or {}
            _seg_map = {s["구간"]: s for s in (_bt.get("segments") or [])}
            def _seg_txt(_lab):
                _s = _seg_map.get(_lab)
                return (f"{_s['누적 수익률(%)']:+.1f}% · 승률 {_s['승률(%)']:.0f}%"
                        if _s else "—")
            _cmp_rows.append({
                "전략": _sdef["이름"],
                "누적 수익률(10년)": pct(_stt.get("total_return")),
                "최근 3년": _seg_txt("최근 3년"),
                "최근 3년 이전": _seg_txt("최근 3년 이전"),
                "CAGR": pct(_stt.get("cagr")),
                "샤프": (f"{_stt['sharpe']:.2f}"
                         if not np.isnan(_stt.get("sharpe", np.nan)) else "—"),
                "MDD": pct(_stt.get("mdd")),
                "2주 승률": (f"{_stt['기간 승률(%)']:.0f}% "
                             f"({_stt.get('승리 기간', 0)}/{_stt.get('기간 수', 0)}기간)"
                             if not np.isnan(_stt.get("기간 승률(%)", np.nan))
                             else "—"),
                "벤치마크 누적": pct(_stt.get("벤치마크 누적 수익률")),
            })
        st.dataframe(pd.DataFrame(_cmp_rows), width="stretch", hide_index=True)
        st.caption("벤치마크는 S&P500 50% + KOSPI 50%를 일별 수익률로 "
                   "가중해 복리 누적한 값입니다(매일 50/50 재조정, 한쪽 시장 휴장일은 "
                   "그 지수 수익률 0%로 처리, 가격지수라 "
                   "배당 미반영, 환율 미반영이라 각국 통화 수익률 평균). "
                   "거래비용·세금·슬리피지 미반영입니다. "
                   + PIT_UNIVERSE_CAPTION
                   + " 상장 후 종가 65거래일이 쌓이기 전 구간에서는 해당 "
                   "종목을 선정에서 제외합니다. 구간별 성과(최근 3년/이전/"
                   "전반/후반)로 특정 구간에만 통한 전략인지 함께 "
                   "확인하세요.")
        with st.expander("📅 반월 백테스트 모집단 (월중·월말 시총 상위 "
                         "국내 100 + 해외 100, 반월 교체)"):
            st.dataframe(pd.DataFrame(pit_universe_rows()),
                         width="stretch", hide_index=True)
            st.caption("표는 연도별 12월말 스냅샷만 보여주며, 실제 "
                       "모집단은 2015-12~2026-11 반월 스냅샷 264개로 "
                       "교체됩니다. 국내 원천: KRX 정보데이터시스템 "
                       "전종목 시세(코스피+코스닥 보통주, 우선주·스팩 "
                       "제외, 리츠·인프라 포함) 스냅샷일 이하 마지막 "
                       "거래일. 해외 원천: CompaniesMarketCap 종목별 "
                       "시총 시리즈(미국 상장·ADR·복수클래스 총액, "
                       "2015~2019 월별·2020년 이후 주별 포인트 중 "
                       "스냅샷일 이하 최근 값). 후보 풀은 기존 연말 "
                       "모집단 합집합+현재 시총 상위 미국 상장+S&P500 "
                       "역대 구성종목이라 풀에 없던 종목의 월중 진입은 "
                       "놓칠 수 있습니다. CMC에 없는 피인수 4종목"
                       "(CELG·RAI·TWX·구 FOXA)은 보존 가격×주식수로 "
                       "복원했고, 시총이 약 5배 과대했던 FMX·KOF는 "
                       "제외했습니다. 상장폐지·피인수 종목 가격은 "
                       "야후에 없어 파일로 보존해 포함했습니다(국내 "
                       "13종목·해외 11종목, 구 FOXA는 Class B인 FOX "
                       "프록시). 합병 대가(현금·주식교환)는 마지막 "
                       "종가 이후 반영되지 않습니다. 모집단 교체 시점과 "
                       "선정 가능 종목 수는 각 전략 상세보기의 기간별 "
                       "기록에서 확인할 수 있습니다.")
        for _si, _sdef in enumerate(STRATEGY_DEFS):
            _name = _sdef["이름"]
            _b = buckets.get(_name, {})
            st.markdown(f"#### {_si + 1}. {_name} 전략")
            st.markdown(f"**규칙** — {_sdef['규칙']}")
            st.markdown(f"**선정 horizon** — {STRATEGY_HORIZON} · "
                        f"**한계** — {_sdef['한계']}")
            _picks_b = _b.get("picks")
            if _picks_b is None or _picks_b.empty:
                st.info("이 전략의 추천 종목을 계산하지 못했습니다.")
            else:
                for _mkt, _flag in (("미국", "🇺🇸"), ("한국", "🇰🇷")):
                    _sub = _picks_b[_picks_b["시장"] == _mkt]
                    st.markdown(f"##### {_flag} {_mkt} 상위 {len(_sub)}개")
                    if _sub.empty:
                        st.info("추천 종목을 계산하지 못했습니다.")
                        continue
                    _cols = (["종목", "회사명", "버킷 점수"]
                             if "회사명" in _sub.columns and _mkt == "미국"
                             else ["종목", "버킷 점수"])
                    st.dataframe(_sub[_cols], width="stretch", hide_index=True)
                    for _, _r in _sub.iterrows():
                        st.markdown(f"- **{_r['종목']}** ({_r['버킷 점수']}점): {_r['근거']}"
                                    + (f"  \n  ⚠️ 주의: {_r['주의']}"
                                       if _r["주의"] != "—" else ""))
                if _name == "시황":
                    st.caption("한국 종목 실수급 교차확인은 데일리 탭의 "
                               "'한국 추천 종목 실수급 교차확인' 표를 확인하세요 "
                               "(종합 추천 기준, 네이버 금융 실데이터).")
            render_bucket_backtest(
                _name, _b.get("backtest"), "S&P500 50% + KOSPI 50%",
                f"t_picks_bt_{_si}",
                "거래비용·세금·슬리피지 미반영. "
                + PIT_UNIVERSE_CAPTION
                + " 상장 후 65거래일 미만 구간은 선정 제외, 배당 재투자 "
                "미반영(가격 수익률), 과거 성과가 미래 수익을 보장하지 "
                "않습니다.",
                bt_state=("done" if _b.get("backtest") is not None
                          else "failed" if _name in _bt_failed
                          else "not_run"))
        # 전략 변경 히스토리
        st.markdown("#### 📜 전략 변경 히스토리")
        st.markdown("전략을 추가·변경·삭제할 때마다 여기에 기록합니다. "
                    f"전략은 최소 5개를 유지합니다(현재 {len(STRATEGY_DEFS)}개).")
        st.dataframe(pd.DataFrame(STRATEGY_HISTORY),
                     width="stretch", hide_index=True)
        if brief.get("failed"):
            with st.expander(f"조회 실패 {len(brief['failed'])}건 (추천에서 제외됨)"):
                st.write(", ".join(brief["failed"]))

# ---------------- [탭 10] 덕칠이 챗봇 ----------------
with tab10:
    st.markdown("### 🤖 덕칠이 챗봇 — 대시보드 데이터로 답합니다")
    st.markdown('<p class="section-note">이 챗봇은 LLM이 아니라 대시보드가 계산한 '
                '실제 데이터(데일리 지수·레짐·추천·버킷 백테스트·네이버 실수급)에 '
                '근거해 규칙으로 답합니다. Muse 대화 에이전트(덕칠이) 본인이 '
                '이 안에 들어 있는 것은 아니에요. 깊은 해석은 아래 스냅샷을 '
                'Muse 채팅에 붙여넣어 이어가세요. 투자 자문이 아닙니다.</p>',
                unsafe_allow_html=True)
    if "chat_messages" not in st.session_state:
        st.session_state["chat_messages"] = [{
            "role": "assistant",
            "content": ("안녕하세요. 오늘 시장·레짐·추천 종목·백테스트·종목 수급을 "
                        "대시보드 계산 데이터로 답해 드릴게요. 아래 추천 질문을 "
                        "누르거나 직접 물어보세요. 첫 질문 때 데일리 자료를 "
                        "조회합니다(1시간 캐시)."),
        }]
    for _msg in st.session_state["chat_messages"]:
        with st.chat_message(_msg["role"]):
            st.markdown(_msg["content"])
    st.markdown("**추천 질문**")
    _sug_cols = st.columns(3)
    _pending_q = None
    for _i, _sug in enumerate(CHATBOT_SUGGESTIONS):
        if _sug_cols[_i % 3].button(_sug, key=f"t10_sug_{_i}"):
            _pending_q = _sug
    _typed_q = st.chat_input("예: 삼성전자 수급 어때? / 백테스트 승률 근거 보여줘",
                             key="t10_input")
    _question = _typed_q or _pending_q
    if _question:
        st.session_state["chat_messages"].append(
            {"role": "user", "content": _question})
        st.session_state["chat_last_question"] = _question
        with st.spinner("데일리 자료 조회·답변 생성 중... (캐시가 있으면 바로 답합니다)"):
            _brief = fetch_daily_briefing(BACKTEST_CACHE_VERSION)
            _stock_names = (DAILY_UNIVERSE_US + DAILY_UNIVERSE_KR
                            + pension_etf_names()
                            + list(KR_CODE_MAP.keys()))
            _parsed = chatbot_intent(_question, _stock_names)
            _flow_row = None
            _stock = _parsed.get("stock")
            # 한국 종목 수급 질문인데 데일리 교차확인 표에 없으면 그 종목만
            # 네이버 실수급을 따로 조회한다(1시간 캐시). 미국 종목은 해당 없음.
            if _stock and _stock in KR_CODE_MAP and \
                    _parsed["intent"] in ("flow", "stock"):
                _check = _brief.get("kr_flow_check")
                _in_check = (_check is not None and not _check.empty
                             and "종목" in _check.columns
                             and (_check["종목"] == _stock).any())
                if not _in_check:
                    _tbl, _failed = fetch_investor_flows((_stock,))
                    if _tbl is not None and not _tbl.empty:
                        _flow_row = _tbl.iloc[0].to_dict()
            _answer = chatbot_answer(_question, _brief, flow_row=_flow_row,
                                     stock_names=_stock_names)
        st.session_state["chat_messages"].append(
            {"role": "assistant", "content": _answer})
        st.rerun()
    _cc1, _cc2 = st.columns(2)
    with _cc1:
        if st.button("챗봇 데이터 불러오기 (데일리 조회)", key="t10_load"):
            with st.spinner("데일리 자료 조회 중..."):
                _brief = fetch_daily_briefing(BACKTEST_CACHE_VERSION)
            st.session_state["chat_messages"].append({
                "role": "assistant",
                "content": chatbot_answer("오늘 시장 한줄 요약해줘", _brief,
                                          stock_names=DAILY_UNIVERSE_US
                                          + DAILY_UNIVERSE_KR),
            })
            st.rerun()
    with _cc2:
        if st.button("대화 초기화", key="t10_clear"):
            st.session_state.pop("chat_messages", None)
            st.session_state.pop("chat_snapshot", None)
            st.rerun()
    # Muse 연동: 스냅샷+질문을 복사해 덕칠이 채팅에 붙여넣는다.
    # 딥링크는 확실하지 않아 만들지 않는다.
    with st.expander("🔗 덕칠이(Muse)에게 물어보기 — 현재 스냅샷 복사해서 붙여넣기"):
        st.markdown("현재 대시보드 계산값(기준일·레짐·주요 지수·추천종목·"
                    "버킷 백테스트 요약·실수급)과 질문을 한 텍스트로 묶어 드립니다. "
                    "아래 텍스트를 복사해 Muse 채팅(덕칠이)에 붙여넣으면 "
                    "맥락이 그대로 이어져요.")
        _claude_q = st.text_input(
            "덕칠이에게 물을 질문",
            value=st.session_state.get("chat_last_question", ""),
            key="t10_claude_q")
        if st.button("스냅샷 텍스트 생성", key="t10_snapshot_btn"):
            with st.spinner("스냅샷 생성 중... (데일리 자료 조회, 1시간 캐시)"):
                _brief = fetch_daily_briefing(BACKTEST_CACHE_VERSION)
            st.session_state["chat_snapshot"] = chatbot_context_text(
                _claude_q, _brief)
        if st.session_state.get("chat_snapshot"):
            st.code(st.session_state["chat_snapshot"], language="markdown")
            st.caption("위 텍스트 전체를 복사해 Muse 채팅에 붙여넣으세요. "
                       "스냅샷 수치는 생성 시점 기준이며, 투자 자문이 아닙니다.")


st.markdown("---")
st.caption("본 대시보드는 투자 자문이 아닙니다. 데이터 지연·오류가 있을 수 있으며, 탭 7의 투자자별 포지션 영역은 시뮬레이션이며, 수급 지표는 가격·거래량 기반 프록시입니다. 최종 투자 판단과 책임은 투자자 본인에게 있습니다.")
