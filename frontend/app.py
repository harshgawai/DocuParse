"""
app.py – DocuParse Streamlit front-end
Always launch via: python -X utf8 -m streamlit run app.py
Or use run.bat which sets the correct environment.
"""
import sys
import io
import os

# Ensure the root project directory is in the path so we can import 'backend'
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── Enforce UTF-8 on stdout/stderr as the very first thing ───────────────────
# This MUST run before any library code that might print to the terminal.
# Streamlit on Windows defaults to cp1252 which crashes on block/box chars.
for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, 'reconfigure'):
        try:
            _s.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass

import streamlit as st
import pandas as pd
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
from backend.database import init_db, SessionLocal
from backend.models import InvoiceRecord
from backend.extractor import extract_invoice_data

st.set_page_config(
    page_title="DocuParse | High-Throughput OCR",
    page_icon="📄",
    layout="wide",
)

init_db()

# ─── Premium CSS ─────────────────────────────────────────────────────────────
st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;600;700;800&display=swap');

    html, body, [class*="css"] { font-family: 'Inter', sans-serif; }

    .stApp { background: linear-gradient(135deg, #0f0c29, #302b63, #24243e); }

    h1 {
        background: linear-gradient(90deg, #a78bfa, #60a5fa, #34d399);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        font-weight: 800;
        font-size: 2.6rem !important;
    }

    h2, h3 { color: #e2e8f0 !important; }
    p, li, label, .stMarkdown { color: #cbd5e1 !important; }

    .stButton > button {
        background: linear-gradient(135deg, #7c3aed, #2563eb);
        color: #fff;
        border: none;
        border-radius: 10px;
        padding: 0.55rem 1.4rem;
        font-weight: 700;
        transition: all 0.25s ease;
    }
    .stButton > button:hover {
        transform: translateY(-2px);
        box-shadow: 0 8px 24px rgba(124,58,237,0.5);
        filter: brightness(1.1);
    }

    [data-testid="stFileUploader"] {
        background: rgba(255,255,255,0.05);
        border: 2px dashed rgba(139,92,246,0.55);
        border-radius: 14px;
        padding: 1rem;
    }

    .stDataFrame, [data-testid="stDataEditor"] {
        background: rgba(255,255,255,0.04) !important;
        border-radius: 12px;
        border: 1px solid rgba(255,255,255,0.1);
    }

    .streamlit-expanderHeader {
        background: rgba(255,255,255,0.06) !important;
        border-radius: 10px !important;
        color: #e2e8f0 !important;
        font-weight: 600 !important;
    }

    .stProgress > div > div { background: linear-gradient(90deg, #7c3aed, #2563eb) !important; }

    [data-testid="stMetric"] {
        background: rgba(255,255,255,0.06);
        border-radius: 12px;
        padding: 0.8rem 1rem;
        border: 1px solid rgba(255,255,255,0.10);
    }
    [data-testid="stMetricValue"] { color: #a78bfa !important; font-size: 1.6rem !important; }
    [data-testid="stMetricLabel"] { color: #94a3b8 !important; }
</style>
""", unsafe_allow_html=True)

# ─── Header ──────────────────────────────────────────────────────────────────
st.title("📄 DocuParse")
st.markdown(
    "<p style='font-size:1.05rem;color:#94a3b8;margin-top:-0.5rem;'>"
    "High-Throughput Local Document Extraction — PDF · Word · Images · Text"
    "</p>",
    unsafe_allow_html=True,
)
st.divider()

# ─── Upload zone ──────────────────────────────────────────────────────────────
uploaded_files = st.file_uploader(
    "Drop your invoices, receipts, or documents here",
    type=["jpg", "jpeg", "png", "pdf", "doc", "docx", "txt"],
    accept_multiple_files=True,
    help="Supported: PDF, Word (.docx), plain text, JPG/PNG images",
)

if uploaded_files:
    col1, col2, col3 = st.columns(3)
    col1.metric("Files Queued", len(uploaded_files))
    col2.metric("Formats", len({f.name.rsplit('.', 1)[-1].lower() for f in uploaded_files}))
    col3.metric("Workers", min(4, len(uploaded_files)))

    st.markdown("")
    if st.button("⚡ Start Batch Extraction", use_container_width=True):
        progress_bar = st.progress(0)
        status_text  = st.empty()
        results      = []
        start_time   = time.time()
        workers      = min(4, len(uploaded_files))

        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(extract_invoice_data, f.getvalue(), f.name): f.name
                for f in uploaded_files
            }
            done = 0
            for future in as_completed(future_map):
                fname = future_map[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append({
                        'filename':     fname,
                        'vendor_name':  '⚠ Error',
                        'total_amount': None,
                        'date_issued':  None,
                        'raw_text':     str(exc),
                        'tables':       [],
                    })
                done += 1
                progress_bar.progress(done / len(uploaded_files))
                status_text.text(f"Processed {done}/{len(uploaded_files)}: {fname}")

        elapsed = time.time() - start_time
        status_text.success(f"✅ Done in {elapsed:.2f}s — {len(results)} document(s) processed")
        st.session_state['extracted_data'] = results

# ─── Results ──────────────────────────────────────────────────────────────────
if st.session_state.get('extracted_data'):
    results = st.session_state['extracted_data']
    st.divider()
    st.markdown("## 📊 Extracted Results")

    # Summary table (editable)
    st.markdown("### Summary — edit before saving")
    summary_rows = [
        {
            'filename':     r['filename'],
            'vendor_name':  r['vendor_name'],
            'date_issued':  r['date_issued'] or '',
            'total_amount': r['total_amount'] if r['total_amount'] is not None else 0.0,
        }
        for r in results
    ]
    edited_df = st.data_editor(
        pd.DataFrame(summary_rows),
        num_rows='dynamic',
        use_container_width=True,
        column_config={
            'total_amount': st.column_config.NumberColumn('Total Amount ($)', format='$%.2f'),
        },
    )

    # Per-document details
    st.markdown("### 📑 Per-Document Details")
    for r in results:
        tables = r.get('tables', [])
        raw    = r.get('raw_text', '')
        label  = f"**{r['filename']}**  —  {r['vendor_name']}"
        with st.expander(label, expanded=False):
            info_col, text_col = st.columns([1, 2])
            with info_col:
                st.markdown("**Extracted Fields**")
                st.markdown(f"- 🏢 **Vendor:** {r['vendor_name']}")
                st.markdown(f"- 📅 **Date:** {r.get('date_issued') or 'Not found'}")
                amt = r.get('total_amount')
                st.markdown(f"- 💵 **Total:** {'${:,.2f}'.format(amt) if amt else 'Not found'}")
                st.markdown(f"- 📋 **Tables found:** {len(tables)}")
            with text_col:
                st.markdown("**Raw Extracted Text**")
                st.text_area(
                    label='raw',
                    value=raw[:3000] + ('…' if len(raw) > 3000 else ''),
                    height=200,
                    key=f"rawtext_{r['filename']}",
                    label_visibility='collapsed',
                )

            if tables:
                st.markdown(f"**📋 Tables ({len(tables)} detected)**")
                for idx, tbl_df in enumerate(tables):
                    st.markdown(f"*Table {idx + 1}*")
                    st.dataframe(tbl_df, use_container_width=True)
            else:
                st.info("No structured tables detected in this document.")

    # Save / Clear
    st.divider()
    col_save, col_clear = st.columns([3, 1])
    with col_save:
        if st.button("💾 Save Summary to Database", use_container_width=True):
            session = SessionLocal()
            try:
                for _, row in edited_df.iterrows():
                    session.add(InvoiceRecord(
                        filename=row['filename'],
                        vendor_name=row['vendor_name'],
                        date_issued=row['date_issued'] or None,
                        total_amount=float(row['total_amount']) if row['total_amount'] else None,
                    ))
                session.commit()
                st.success("🎉 Records saved to local database!")
                del st.session_state['extracted_data']
                st.rerun()
            except Exception as e:
                session.rollback()
                st.error(f"Save failed: {e}")
            finally:
                session.close()
    with col_clear:
        if st.button("🗑 Clear Results", use_container_width=True):
            del st.session_state['extracted_data']
            st.rerun()
