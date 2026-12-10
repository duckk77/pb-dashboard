"""
PB 전문 투자 대시보드 v2 - 세련된 Private Banking 스타일 리디자인
실행: streamlit run pb_dashboard_v2.py
필요 패키지: streamlit, FinanceDataReader, yfinance, plotly, pandas, numpy, pykrx
"""
import datetime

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
    from pykrx import stock as krx_stock
except Exception:
    krx_stock = None

# ============================================================
# 0. 페이지 / 테마 설정
# ============================================================
st.set_page_config(
    page_title="PB 전문 투자 대시보드",
    page_icon="◆",
    layout="wide",
    initial_sidebar_state="expanded",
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
        legend=dict(bgcolor="rgba(0,0,0,0)", orientation="h", y=1.08, x=0),
        hovermode="x unified",
        margin=dict(l=10, r=10, t=46, b=10),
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
    .section-note { color:#5B6472; font-size:13px; margin-top:-6px; }
    hr { border-color:#E6E8EC; }
    </style>
    <div class="hero">
      <h1>◆ PB 전문 투자 대시보드 <span class="gold">— Private View</span></h1>
      <p>기술적 분석 · 글로벌 매크로 비교 · 밸류에이션 · 포트폴리오 · 배당 · 퀀트 스크리너 · 파생 관제 · ETF 수급</p>
    </div>
    """,
    unsafe_allow_html=True,
)

with st.sidebar:
    st.markdown("### ⚙️ 차트 공통 설정")
    freq_option = st.selectbox("데이터 주기", ["일봉", "주봉", "월봉", "연봉"], index=0)
    use_log_scale = st.checkbox("Y축 로그 스케일", value=False)
    st.markdown("---")
    st.caption("데이터: Yahoo Finance · FinanceDataReader(FRED/KRX) · pykrx")
    st.caption("색상 관례: 상승 빨강 / 하락 파랑 (국내 기준)")
freq_map = {"일봉": "D", "주봉": "W", "월봉": "ME", "연봉": "YE"}
resample_freq = freq_map[freq_option]

# ============================================================
# 1. 유니버스 / 사전
# ============================================================
TOP_US_100 = list(dict.fromkeys([
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG", "META", "TSLA", "BRK-B", "UNH",
    "JPM", "V", "JNJ", "XOM", "MA", "AVGO", "PG", "HD", "CVX", "ABBV", "COST", "MRK",
    "PEP", "KO", "ABT", "ADBE", "TMO", "WMT", "MCD", "BAC", "PFE", "CSCO", "CRM", "LIN",
    "ACN", "NFLX", "AMD", "ORCL", "DHR", "INTC", "TXN", "PM", "MS", "RTX", "UNP", "AMGN",
    "LOW", "HON", "IBM", "SPGI", "NKE", "INTU", "COP", "CAT", "GS", "NEE", "GE", "BKNG",
    "PLD", "AXP", "ISRG", "AMT", "MDLZ", "GILD", "SYK", "TJX", "ADI", "LMT", "CVS", "DE",
    "EL", "MU", "VRTX", "CB", "MMC", "BSX", "CI", "PANW", "REGN", "LRCX", "ADP", "SLB",
    "FI", "ETN", "SNPS", "CDNS", "ZTS", "WM", "ITW", "SHW", "CL", "APD", "MCO", "EOG",
    "PH", "MAR", "T", "ABNB", "GD",
]))

TOP_KR_100_NAMES = [
    "삼성전자", "SK하이닉스", "LG에너지솔루션", "삼성바이오로직스", "현대차", "기아", "셀트리온",
    "POSCO홀딩스", "NAVER", "카카오", "삼성SDI", "LG화학", "삼성물산", "현대모비스", "KB금융",
    "신한지주", "카카오뱅크", "삼성생명", "하나금융지주", "LG전자", "한국전력", "메리츠금융지주",
    "SK이노베이션", "HMM", "우리금융지주", "기업은행", "크래프톤", "삼성화재", "KT&G",
    "HD현대중공업", "삼성전기", "두산에너빌리티", "포스코퓨처엠", "한화에어로스페이스", "고려아연",
    "대한항공", "KT", "SK", "에코프로비엠", "에코프로", "아모레퍼시픽", "한화오션", "삼성에스디에스",
    "현대글로비스", "S-Oil", "LG생활건강", "엔씨소프트", "한온시스템", "현대건설", "LG", "두산밥캣",
    "금양", "한화솔루션", "현대제철", "코웨이", "강원랜드", "HPSP", "유한양행", "롯데지주", "삼성증권",
    "카카오페이", "한국금융지주", "한미약품", "삼성중공업", "한국타이어앤테크놀로지", "현대중공업",
    "SK아이이테크놀로지", "SK스퀘어", "오리온", "미래에셋증권", "DB손해보험", "한진칼", "팬오션", "GS",
    "한국가스공사", "현대백화점", "포스코인터내셔널", "넷마블", "두산", "호텔신라", "LS", "GS건설",
    "대한유화", "HD현대", "이마트", "한국앤컴퍼니", "롯데쇼핑", "CJ제일제당", "한화", "신세계",
    "금호석유", "SK바이오사이언스", "SK바이오팜", "에스원", "제이콘텐트리", "제이와이피엔터", "에스엠",
]

THEME_MAP = {
    "AI/반도체": ["NVDA", "TSM", "AVGO", "ASML", "AMD", "QCOM", "삼성전자", "SK하이닉스", "한미반도체"],
    "빅테크": ["AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA"],
    "바이오": ["LLY", "NVO", "JNJ", "PFE", "MRK", "삼성바이오로직스", "셀트리온", "알테오젠", "유한양행"],
    "금융": ["JPM", "BAC", "GS", "MS", "KB금융", "신한지주", "하나금융지주", "메리츠금융지주"],
    "직접입력": [],
}

MACRO_DICT = {
    "필라델피아 반도체 지수": {"ticker": "^SOX", "source": "yf"},
    "대만 가권 지수 (TSMC 중심)": {"ticker": "^TWII", "source": "yf"},
    "WTI 원유": {"ticker": "CL=F", "source": "yf"},
    "브렌트유 (Brent)": {"ticker": "BZ=F", "source": "yf"},
    "구리 (Copper)": {"ticker": "HG=F", "source": "yf"},
    "금 (Gold)": {"ticker": "GC=F", "source": "yf"},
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

krx_df = load_krx_data()

def get_yf_ticker(name_or_ticker: str) -> str:
    if not krx_df.empty and name_or_ticker in krx_df["Name"].values:
        row = krx_df[krx_df["Name"] == name_or_ticker].iloc[0]
        return f"{row['Code']}.KS" if row["Market"] in ["KOSPI", "KOSPI200"] else f"{row['Code']}.KQ"
    return str(name_or_ticker).upper()

def find_theme_and_peers(target: str):
    for theme, peers in THEME_MAP.items():
        if target.upper() in [p.upper() for p in peers] or target in peers:
            return theme, ", ".join([p for p in peers if p.upper() != target.upper() and p != target])
    return "직접입력", ""

@st.cache_data(ttl=1800, show_spinner=False)
def fetch_data(name_or_ticker: str, start_date):
    """종목명 / 티커 / 매크로 이름 -> OHLCV DataFrame (실패 시 None)."""
    try:
        df = None
        if not krx_df.empty and name_or_ticker in krx_df["Name"].values:
            if fdr is None:
                return None
            symbol = krx_df[krx_df["Name"] == name_or_ticker]["Code"].values[0]
            df = fdr.DataReader(symbol, start_date)
        elif name_or_ticker in MACRO_DICT:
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
            if yf is None:
                return None
            df = yf.download(str(name_or_ticker).upper(), start=start_date, progress=False, auto_adjust=False)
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
    except Exception:
        return None

def fetch_multi(names, start_date):
    """여러 자산을 종가 DataFrame 하나로 합치기."""
    out = pd.DataFrame()
    for a in names:
        d = fetch_data(a, start_date)
        if d is not None and not d.empty and "Close" in d.columns:
            s = d["Close"]
            s.name = a
            out = s.to_frame() if out.empty else out.join(s, how="outer")
    return out.ffill().dropna(how="all") if not out.empty else out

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

def style_fig(fig, height=560, title=None):
    fig.update_layout(template="pb", height=height, hovermode="x unified",
                      legend=dict(orientation="h", y=1.08, x=0))
    if title:
        fig.update_layout(title=dict(text=title, x=0, font=dict(size=15, color=NAVY)))
    return fig

def download_csv(df: pd.DataFrame, label: str, filename: str):
    st.download_button(label, df.to_csv().encode("utf-8-sig"),
                       file_name=filename, mime="text/csv")

def pct(x, digits=2):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x*100:+.{digits}f}%"


# ============================================================
# 3. 탭 구성
# ============================================================
tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8 = st.tabs([
    "기술적 분석", "글로벌 비교", "섹터 밸류에이션", "포트폴리오",
    "배당 트래커", "퀀트 스크리너", "파생 관제", "ETF 왝더독",
])

# ---------------- [탭 1] 기술적 분석 ----------------
with tab1:
    c1, c2 = st.columns([1, 4])
    with c1:
        st.subheader("종목 · 지표")
        target_t1 = st.text_input("분석할 종목/티커", "NVDA", key="t1")
        chart_type = st.radio("차트 형식", ["봉형식 (Candle)", "선형식 (Line)"], index=0)
        p_t1 = st.slider("조회 기간(일)", 30, 3650, 1825, step=30, key="t1_slider")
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
                k1, k2, k3, k4, k5, k6 = st.columns(6)
                k1.metric("현재가", f"{stats['last']:,.2f}")
                k2.metric("기간 수익률", pct(stats["total_return"]))
                k3.metric("연환산 변동성", pct(stats["vol"], 1).replace("+", ""))
                k4.metric("샤프 지수", f"{stats['sharpe']:.2f}" if not np.isnan(stats["sharpe"]) else "—")
                k5.metric("최대 낙폭 (MDD)", pct(stats["mdd"]))
                pos = (stats["last"] - stats["low_52w_proxy"]) / max(stats["high_52w_proxy"] - stats["low_52w_proxy"], 1e-9)
                k6.metric("최근 1년 고점 대비 위치", f"{pos*100:.0f}%")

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
                st.markdown(f'<div class="insight"><b>오늘의 신호 요약 · {target_t1}</b><br>' + " &nbsp;|&nbsp; ".join(signals) + "</div>", unsafe_allow_html=True)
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
            if use_log_scale:
                fig.update_yaxes(type="log", row=1, col=1)
            fig.update_layout(xaxis_rangeslider_visible=False)
            st.plotly_chart(style_fig(fig, height=820, title=f"{target_t1} · {freq_option}"), width="stretch")
            download_csv(df, "📥 분석 데이터 CSV 다운로드", f"{target_t1}_analysis.csv")

# ---------------- [탭 2] 글로벌 비교 ----------------
with tab2:
    st.markdown("### 글로벌 다중 자산 비교")
    st.markdown('<p class="section-note">왼쪽 축은 주식, 오른쪽 축은 매크로 지표. 정규화 모드에서는 출발점을 0%로 통일합니다.</p>', unsafe_allow_html=True)
    c3, c4 = st.columns([1, 4])
    with c3:
        l_in = st.text_input("좌측 Y축 (주식, 쉼표 구분)", "삼성전자, NVDA", key="t2_l")
        r_in = st.multiselect("우측 Y축 (매크로 지표)", options=list(MACRO_DICT.keys()),
                               default=["미국 10년물 국채금리", "미국 10Y-2Y 장단기 금리차", "원/달러 환율"], key="t2_r")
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
            if use_log_scale and not norm:
                f2.update_yaxes(type="log", secondary_y=False); f2.update_yaxes(type="log", secondary_y=True)
            st.plotly_chart(style_fig(f2, height=600, title="다중 자산 비교"), width="stretch")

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
                                          zmin=-1, zmax=1, text=np.round(cm.values, 2), texttemplate="%{text}"))
                st.plotly_chart(style_fig(fc, height=440, title="일별 수익률 상관관계"), width="stretch")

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
                if use_log_scale:
                    f_abs.update_yaxes(type="log", secondary_y=False, row=1, col=1)
                    f_abs.update_yaxes(type="log", secondary_y=True, row=1, col=1)
                st.plotly_chart(style_fig(f_abs, height=620, title=f"{abs_l_single} vs {abs_r_in} (절대값)"), width="stretch")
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
                if use_log_scale:
                    f3.update_yaxes(type="log")
                st.plotly_chart(style_fig(f3, height=420, title=f"{t_a} · 최근 3년 주가"), width="stretch")
            st.markdown("#### 섹터 내 경쟁사 펀더멘털 비교")
            pl = list(dict.fromkeys([t_a] + [s.strip() for s in pa.split(",") if s.strip()]))
            res = []
            with st.spinner("펀더멘털 로딩 중..."):
                for p in pl:
                    try:
                        tk = yf.Ticker(get_yf_ticker(p)).info
                        res.append({
                            "종목명": p,
                            "PER(TTM)": tk.get("trailingPE", np.nan),
                            "Fwd PER": tk.get("forwardPE", np.nan),
                            "PBR": tk.get("priceToBook", np.nan),
                            "ROE(%)": (tk.get("returnOnEquity") or np.nan) * 100 if tk.get("returnOnEquity") else np.nan,
                            "영업이익률(%)": (tk.get("operatingMargins") or np.nan) * 100 if tk.get("operatingMargins") else np.nan,
                            "배당수익률(%)": (tk.get("dividendYield") or 0) * 100,
                            "시총(10억$)": (tk.get("marketCap") or np.nan) / 1e9,
                            "대상여부": "대상" if p == t_a else "피어",
                        })
                    except Exception:
                        pass
            if res:
                vdf = pd.DataFrame(res)
                st.dataframe(
                    vdf.set_index("종목명").drop(columns=["대상여부"]).round(2).style
                    .background_gradient(subset=["ROE(%)", "영업이익률(%)"], cmap="Greens")
                    .background_gradient(subset=["Fwd PER"], cmap="Reds"),
                    width="stretch",
                )
                # PER x ROE 산점도 (신규)
                sdf = vdf.dropna(subset=["Fwd PER", "ROE(%)"])
                if len(sdf) >= 2:
                    fs = px.scatter(sdf, x="Fwd PER", y="ROE(%)", size="시총(10억$)", color="대상여부",
                                    text="종목명", color_discrete_map={"대상": UP, "피어": NAVY},
                                    labels={"Fwd PER": "Forward PER (배)", "ROE(%)": "ROE (%)"})
                    fs.update_traces(textposition="top center")
                    st.plotly_chart(style_fig(fs, height=460, title="밸류에이션 맵 — 싸면서(Fwd PER↓) 잘 버는(ROE↑) 종목 찾기"), width="stretch")
                download_csv(vdf, "📥 밸류에이션 표 CSV", "valuation_peers.csv")
            else:
                st.warning("펀더멘털 데이터를 가져오지 못했습니다.")


# ---------------- [탭 4] 포트폴리오 ----------------
with tab4:
    st.markdown("### 포트폴리오 백테스트")
    st.markdown('<p class="section-note">상관관계, 누적 성과, 낙폭, 그리고 벤치마크(SPY) 대비 성과를 함께 봅니다. 월간 리밸런싱 시뮬레이션도 지원합니다.</p>', unsafe_allow_html=True)
    ct4_1, ct4_2 = st.columns([1, 4])
    with ct4_1:
        pt = st.text_input("분석 자산 (쉼표 구분)", "QQQ, SPY, AAPL, MSFT, GLD", key="t4_t")
        pp = st.slider("백테스트 기간 (일)", 30, 3650, 1095, key="t4_p")
        ps = pd.Timestamp.now() - pd.Timedelta(days=pp)
        rebalance = st.selectbox("리밸런싱", ["없음 (Buy & Hold)", "월간", "분기"], index=1, key="t4_reb")
    with ct4_2:
        if pt:
            al = list(dict.fromkeys([s.strip() for s in pt.split(",") if s.strip()]))
            df_m = fetch_multi(al, ps)
            if not df_m.empty and df_m.shape[1] > 1:
                rd = df_m.pct_change().dropna()
                cm = rd.corr()
                st.subheader("상관관계 히트맵")
                fc = go.Figure(go.Heatmap(z=cm.values, x=cm.columns, y=cm.columns, colorscale="RdBu",
                                          zmin=-1, zmax=1, text=np.round(cm.values, 2), texttemplate="%{text}"))
                st.plotly_chart(style_fig(fc, height=460), width="stretch")

                st.subheader("성과 시뮬레이터")
                sa = st.multiselect("편입 자산", options=list(df_m.columns), default=list(df_m.columns)[:3], key="t4_sa")
                if sa:
                    cl = st.columns(len(sa)); wi = []
                    for i, a in enumerate(sa):
                        with cl[i]:
                            wi.append(st.number_input(f"{a} 비중", 0.0, value=10.0, key=f"w_{a}"))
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
                        st.plotly_chart(style_fig(fb, height=680, title=f"누적 성과 · {rebalance}"), width="stretch")
                        pstats = perf_stats(cr)
                        m1, m2, m3, m4, m5 = st.columns(5)
                        m1.metric("누적 수익률", pct(cr.iloc[-1] / 100 - 1))
                        m2.metric("CAGR", pct(pstats.get("cagr", np.nan)))
                        m3.metric("연 변동성", pct(pstats.get("vol", np.nan), 1).replace("+", ""))
                        m4.metric("샤프 지수", f"{pstats.get('sharpe', np.nan):.2f}")
                        m5.metric("최대 낙폭 (MDD)", pct(dd.min()))
                        # 자산별 기여도 (신규)
                        contrib = (rd[sa].mean() * 252 * nw)
                        contrib_df = pd.DataFrame({"자산": sa, "목표비중(%)": nw * 100, "연 기대수익 기여(%)": contrib * 100}).round(2)
                        st.markdown("#### 자산별 비중 · 수익 기여도")
                        st.dataframe(contrib_df.set_index("자산"), width="stretch")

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
        if target_t5 and yf is not None:
            ticker_yf = get_yf_ticker(target_t5)
            tk = yf.Ticker(ticker_yf)
            df_price = yf.download(ticker_yf, start=start_date_5y, end=end_date, progress=False, auto_adjust=False)
            if isinstance(df_price.columns, pd.MultiIndex):
                df_price.columns = df_price.columns.get_level_values(0)
            if df_price is not None and not df_price.empty:
                if getattr(df_price.index, "tz", None) is not None:
                    df_price.index = df_price.index.tz_localize(None)
                divs = tk.dividends
                if getattr(divs.index, "tz", None) is not None:
                    divs.index = divs.index.tz_localize(None)
                divs_5y = divs[divs.index >= start_date_5y]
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
                if use_log_scale:
                    fig_div.update_yaxes(type="log")
                st.plotly_chart(style_fig(fig_div, height=440, title=f"{target_t5} 주가 · 배당 시점"), width="stretch")

                if not div_plot_data.empty:
                    div_table = div_plot_data.copy().sort_index(ascending=False)
                    raw_yields = (div_table["Amount"] / div_table["Close"]) * 100
                    if len(divs_5y) > 1:
                        median_days = pd.Series(divs_5y.index).diff().dt.days.dropna().abs().median()
                        freq_n = 12 if median_days <= 35 else (4 if median_days <= 100 else (2 if median_days <= 200 else 1))
                    else:
                        freq_n = 1
                    avg_annual_yield = raw_yields.mean() * freq_n
                    # 배당 성장률 (신규)
                    annual_div = divs_5y.groupby(divs_5y.index.year).sum()
                    growth_txt = "—"
                    if len(annual_div) >= 2 and annual_div.iloc[0] > 0:
                        yrs = len(annual_div) - 1
                        growth_txt = f"{((annual_div.iloc[-1]/annual_div.iloc[0])**(1/yrs)-1)*100:+.1f}% / 년"
                    show = pd.DataFrame({
                        "배당금": div_table["Amount"], "배당락일 주가": div_table["Close"],
                        "1회 지급수익률(%)": raw_yields,
                    })
                    show.index = show.index.strftime("%Y-%m-%d")
                    st.markdown("#### 최근 5년 배당 내역")
                    st.dataframe(show.round(4), width="stretch")
                    c1, c2, c3, c4, c5 = st.columns(5)
                    c1.metric("5년 누적 배당금", f"{divs_5y.sum():,.2f} {unit}")
                    c2.metric("회당 평균 배당금", f"{divs_5y.mean():,.2f} {unit}")
                    c3.metric("평균 연간 수익률", f"{avg_annual_yield:.2f}%")
                    c4.metric("지급 횟수", f"{len(divs_5y)}회")
                    c5.metric("연 배당 성장률", growth_txt)
                    # 연도별 배당금 (신규)
                    if len(annual_div) >= 1:
                        fa = go.Figure(go.Bar(x=annual_div.index.astype(str), y=annual_div.values,
                                              marker_color=NAVY, name="연간 배당 합계"))
                        fa.add_trace(go.Scatter(x=annual_div.index.astype(str), y=annual_div.cumsum(),
                                                name="누적 배당", line=dict(color=GOLD, width=2.2), yaxis="y2"))
                        fa.update_layout(yaxis2=dict(overlaying="y", side="right", showgrid=False))
                        st.plotly_chart(style_fig(fa, height=380, title="연도별 배당금 · 누적 배당"), width="stretch")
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
        target_list = TOP_US_100 if market_type == "미국 대형주 (S&P 100)" else TOP_KR_100_NAMES
        res = []
        progress_bar = st.progress(0, text=f"{market_type} 100개사 지표 스캔 중...")
        for i, name in enumerate(target_list):
            try:
                info = yf.Ticker(get_yf_ticker(name)).info
                res.append({
                    "종목명": name,
                    "forwardPE": info.get("forwardPE", np.nan),
                    "priceToBook": info.get("priceToBook", np.nan),
                    "priceToSalesTrailing12Months": info.get("priceToSalesTrailing12Months", np.nan),
                    "enterpriseToEbitda": info.get("enterpriseToEbitda", np.nan),
                    "returnOnEquity": (info.get("returnOnEquity") or np.nan) * 100 if info.get("returnOnEquity") else np.nan,
                    "revenueGrowth": (info.get("revenueGrowth") or np.nan) * 100 if info.get("revenueGrowth") else np.nan,
                    "earningsQuarterlyGrowth": (info.get("earningsQuarterlyGrowth") or np.nan) * 100 if info.get("earningsQuarterlyGrowth") else np.nan,
                    "dividendYield": (info.get("dividendYield") or 0) * 100,
                    "marketCap": info.get("marketCap", np.nan),
                })
            except Exception:
                pass
            progress_bar.progress((i + 1) / len(target_list))
        progress_bar.empty()
        return pd.DataFrame(res)

    st.markdown("### 대형주 100 멀티팩터 퀀트 스크리너")
    col_q1, col_q2 = st.columns([1, 4])
    with col_q1:
        market_sel = st.radio("분석 시장", ["미국 대형주 (S&P 100)", "한국 대형주 (KOSPI 100)"])
        factors_sel = st.multiselect("순위 합산 지표", list(FACTOR_CONFIG.keys()),
                                     default=["PER (Fwd / 낮을수록)", "EV/EBITDA (낮을수록)", "ROE (%) (높을수록)", "이익 성장률 (%) (높을수록)"])
        top_n = st.slider("표시 종목 수", 10, 100, 30, step=5)
        run_btn = st.button("랭킹 분석 실행", type="primary")
    with col_q2:
        if run_btn and factors_sel:
            df_quant = fetch_screener_data_100(market_sel)
            if not df_quant.empty:
                df_rank = df_quant.copy()
                rank_columns = []
                for f in factors_sel:
                    fn = FACTOR_CONFIG[f]["field"]; is_asc = FACTOR_CONFIG[f]["ascending"]
                    col_n = f"{f.split(' ')[0]} 등수"
                    fill_val = 999 if is_asc else -999
                    df_rank[col_n] = df_rank[fn].fillna(fill_val).rank(ascending=is_asc, method="min")
                    rank_columns.append(col_n)
                df_rank["합산 점수"] = df_rank[rank_columns].sum(axis=1)
                df_rank["종합 순위"] = df_rank["합산 점수"].rank(ascending=True, method="min").astype(int)
                # 0-100 정규화 종합점수 (신규): 등수 합산을 직관적 점수로 변환
                max_score = df_rank["합산 점수"].max(); min_score = df_rank["합산 점수"].min()
                df_rank["종합점수(100)"] = 100 * (max_score - df_rank["합산 점수"]) / max(max_score - min_score, 1e-9)
                rename_map = {"forwardPE": "PER", "priceToBook": "PBR", "priceToSalesTrailing12Months": "POR(PSR)",
                              "enterpriseToEbitda": "EV/EBITDA", "returnOnEquity": "ROE(%)",
                              "revenueGrowth": "매출성장(%)", "earningsQuarterlyGrowth": "이익성장(%)", "dividendYield": "배당(%)"}
                display_cols = ["종합 순위", "종목명", "종합점수(100)", "합산 점수"] + rank_columns + [FACTOR_CONFIG[f]["field"] for f in factors_sel]
                df_display = (df_rank[display_cols].sort_values("종합 순위").head(top_n)
                              .reset_index(drop=True).rename(columns=rename_map).round(2))
                st.markdown(f"#### {market_sel} 종합 퀀트 랭킹 · Top {top_n}")
                st.dataframe(df_display.style.background_gradient(subset=["종합점수(100)"], cmap="Greens"),
                             width="stretch", height=560)
                st.success("선택한 팩터들의 등수 합산이 가장 낮은 종목이 상단에 옵니다. 종합점수(100)는 그 순위를 0~100으로 환산한 값입니다.")
                download_csv(df_rank.sort_values("종합 순위"), "📥 전체 랭킹 CSV", "quant_ranking.csv")
            else:
                st.warning("스크리너 데이터를 가져오지 못했습니다.")


# ---------------- [탭 7] 파생 관제 (시뮬레이터) ----------------
with tab7:
    st.markdown("### 코스피200 선물/옵션 투자자별 누적 포지션 관제")
    st.warning("이 탭은 현재 시뮬레이션 데이터로 동작합니다. 실제 KRX 통계로 교체하기 전에는 투자 판단에 사용하지 마세요.")
    st.caption("기준: 한국거래소 파생상품시장 매매확정 통계 (매일 16:00 마감 스냅샷) 형식으로 구성한 모의 데이터")
    col_p1, col_p2 = st.columns([1, 4])
    with col_p1:
        st.subheader("수급 제어판")
        p_start = st.date_input("분석 시작일", value=pd.Timestamp("2026-03-13"))
        p_end = st.date_input("분석 종료일", value=pd.Timestamp("2026-05-21"))
        st.markdown("---")
        show_kospi_index = st.checkbox("KOSPI 200 현물 지수선 (정규화)", value=True)
        show_cash_flow = st.checkbox("외국인 현물 누적 수급선 (정규화)", value=True)
    with col_p2:
        date_range = pd.date_range(start=p_start, end=p_end, freq="B")
        if len(date_range) > 1:
            np.random.seed(42)
            base_kospi = np.linspace(372.50, 395.20, len(date_range)) + np.random.normal(0, 2, len(date_range))
            f_deriv = (base_kospi - 370) * 0.18 + np.random.normal(0, 0.2, len(date_range))
            i_deriv = -f_deriv * 0.65 + np.random.normal(0, 0.1, len(date_range))
            p_deriv = -(f_deriv + i_deriv)
            f_cash = (base_kospi - 370) * 800 + np.random.normal(0, 500, len(date_range))

            m_c1, m_c2, m_c3, m_c4 = st.columns(4)
            m_c1.metric("시장 BASIS", "+2.70 pt", delta="콘탱고 고평가")
            m_c2.metric("이론 BASIS", "+2.15 pt", delta="괴리도 +0.55 pt")
            m_c3.metric("외국인 선물 추정 평단가", "391.20 pt")
            m_c4.metric("외국인 옵션 누적 델타액", "+4,250 억원", delta="롱 우위")
            # 포지션 신호 게이지 (신규)
            sig = float(np.clip(f_deriv[-1] / max(np.abs(f_deriv).max(), 1e-9), -1, 1))
            gauge = go.Figure(go.Indicator(
                mode="gauge+number", value=round(sig * 100, 1),
                title={"text": "외국인 파생 포지션 신호 (-100 숏 ~ +100 롱)"},
                gauge={"axis": {"range": [-100, 100]}, "bar": {"color": NAVY},
                       "steps": [{"range": [-100, 0], "color": "#DCE6F2"}, {"range": [0, 100], "color": "#F2DCDC"}]}))
            st.plotly_chart(style_fig(gauge, height=260), width="stretch")

            summary_data = {
                "투자자 주체": ["외국인 (Foreign)", "기관 (Institution)", "개인 (Retail)"],
                "당일 순매수 (계약)": ["+2,500", "-1,200", "-1,300"],
                "기간 누적 포지션 (계약)": [f"+{int(f_deriv[-1]*10000):,}", f"{int(i_deriv[-1]*10000):,}", f"{int(p_deriv[-1]*10000):,}"],
                "추정 평단가 (pt)": ["391.20", "393.15", "389.50"],
                "총 누적 노출액 (원)": [f"+{f_deriv[-1]:.2f} 조 원", f"{i_deriv[-1]:.2f} 조 원", f"{p_deriv[-1]:.2f} 조 원"],
                "포지션 성격": ["수익권 롱 (상방 주도)", "손실권 숏 (하방 헤지)", "손실권 숏 (하방 베팅)"],
            }
            st.dataframe(pd.DataFrame(summary_data).set_index("투자자 주체"), width="stretch")

            fig_p = go.Figure()
            fig_p.add_trace(go.Scatter(x=date_range, y=f_deriv, mode="lines", name="[파생] 외국인 누적 노출액 (조원)", line=dict(color=TEAL, width=2.4)))
            fig_p.add_trace(go.Scatter(x=date_range, y=i_deriv, mode="lines", name="[파생] 기관 누적 노출액 (조원)", line=dict(color=NAVY2, dash="dash")))
            fig_p.add_trace(go.Scatter(x=date_range, y=p_deriv, mode="lines", name="[파생] 개인 누적 노출액 (조원)", line=dict(color=UP, dash="dot")))
            p_min, p_max = f_deriv.min(), f_deriv.max()
            span = max(p_max - p_min, 1e-9)
            if show_kospi_index:
                scaled = p_min + (base_kospi - base_kospi.min()) * span / max(base_kospi.max() - base_kospi.min(), 1e-9)
                fig_p.add_trace(go.Scatter(x=date_range, y=scaled, mode="lines", name="[현물] KOSPI 200 (스케일 프리)",
                                           line=dict(color="rgba(91,100,114,0.55)", width=1.5),
                                           hovertemplate="코스피 200: %{customdata:.2f} pt<extra></extra>", customdata=base_kospi))
            if show_cash_flow:
                scaled = p_min + (f_cash - f_cash.min()) * span / max(f_cash.max() - f_cash.min(), 1e-9)
                fig_p.add_trace(go.Scatter(x=date_range, y=scaled, mode="lines", name="[현물] 외인 누적 수급 (스케일 프리)",
                                           line=dict(color="rgba(199,120,40,0.6)", width=1.5),
                                           hovertemplate="외인 현물 누적수급: %{customdata:,.0f} 억 원<extra></extra>", customdata=f_cash))
            st.plotly_chart(style_fig(fig_p, height=560, title="투자자별 누적 노출액 추이"), width="stretch")

# ---------------- [탭 8] ETF 왝더독 ----------------
with tab8:
    st.markdown("### 국내 ETF 패시브 자금 추적 (왝더독)")
    st.markdown('<p class="section-note">AUM 500억 이상 · 거래대금 상위 30개 주식형 ETF의 실제 구성내역(PDF)을 전수조사해 패시브 수급이 몰리는 종목을 찾습니다. KRX 연동 특성상 로컬 실행에서 가장 잘 동작합니다.</p>', unsafe_allow_html=True)

    @st.cache_data(ttl=3600, show_spinner=False)
    def fetch_real_krx_etf_data(target_date_str):
        if krx_stock is None:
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
            krx_tickers = krx_stock.get_market_ticker_list(market="ALL")
            ticker_to_name = {t: krx_stock.get_market_ticker_name(t) for t in krx_tickers}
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
                                "종목명": ticker_to_name.get(stock_ticker, f"미분류({stock_ticker})"),
                                "편입비중(%)": weight,
                                "실질유입액(억원)": row[aum_col] * (weight / 100.0) / 100_000_000,
                            })
            return pd.DataFrame(rows), df_top30
        except Exception:
            return pd.DataFrame(), pd.DataFrame()

    default_date = datetime.date.today() - datetime.timedelta(days=1)
    if default_date.weekday() >= 5:
        default_date -= datetime.timedelta(days=default_date.weekday() - 4)
    e_date = st.date_input("수급 추적 기준일자", value=default_date)
    date_str = e_date.strftime("%Y%m%d")
    with st.spinner("KRX ETF 구성내역 조회 중..."):
        df_pdf_master, df_top30_master = fetch_real_krx_etf_data(date_str)

    if df_pdf_master.empty:
        st.warning("선택한 일자의 정산이 진행 중이거나 통신 제한이 발생했습니다. 다른 영업일을 선택해 주세요.")
    else:
        s1, s2, s3 = st.columns(3)
        s1.metric("분석 ETF 수", f"{df_pdf_master['ETF명'].nunique()}개")
        s2.metric("추적 종목 수", f"{df_pdf_master['종목명'].nunique()}개")
        s3.metric("상위 30 ETF 총 실질유입 추정", f"{df_pdf_master['실질유입액(억원)'].sum():,.0f} 억원")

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
                    fig_pie = px.pie(df_pie_raw.head(15), values="편입비중(%)", names="종목명", hole=0.35,
                                     color_discrete_sequence=PALETTE + px.colors.qualitative.Pastel)
                    fig_pie.update_traces(textposition="inside", textinfo="percent+label")
                    fig_pie.update_layout(showlegend=False, margin=dict(t=10, b=10, l=10, r=10))
                    st.plotly_chart(style_fig(fig_pie, height=400), width="stretch")

st.markdown("---")
st.caption("본 대시보드는 투자 자문이 아닙니다. 데이터 지연·오류가 있을 수 있으며, 탭 7은 시뮬레이션 데이터입니다. 최종 투자 판단과 책임은 투자자 본인에게 있습니다.")
