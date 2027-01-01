# ════════════════════════════════════════════════════════════════
# TAXILOG v2 — Standalone Single-File FastAPI Application
#
# Redesigned editorial ledger UI + custom 2-tap analog clock picker.
# 100% data & backup-format compatible with TaxiLog v1 production.
# Deploy to a separate Cloud Run service (e.g. taxilog-v2) and a
# separate GCS bucket so production is never touched.
# ════════════════════════════════════════════════════════════════

import base64
import csv
import hashlib
import hmac
import inspect as _inspect
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import uuid
import zipfile as zf_mod
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse
from xml.sax.saxutils import escape as _xml_escape

import bcrypt as _bcrypt_lib
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

# ── Paths ────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
PICKUPS_F = DATA_DIR / "pickups.json"
CUSTOMERS_F = DATA_DIR / "customers.json"
PROFILE_F = DATA_DIR / "profile.json"
EXPENSES_F = DATA_DIR / "expenses.json"
SHIFTS_F = DATA_DIR / "shifts.json"
DEBRIEFS_F = DATA_DIR / "debriefs.json"
AI_SETTINGS_F = DATA_DIR / "ai_settings.json"

DATA_DIR.mkdir(exist_ok=True)
(BASE_DIR / "static" / "css").mkdir(parents=True, exist_ok=True)
(BASE_DIR / "static" / "js").mkdir(parents=True, exist_ok=True)
(BASE_DIR / "static" / "img").mkdir(parents=True, exist_ok=True)
(BASE_DIR / "templates").mkdir(exist_ok=True)

# ════════════════════════════════════════════════════════════════
# HTML TEMPLATES
# ════════════════════════════════════════════════════════════════

BASE_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{% block title %}TaxiLog{% endblock %}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:ital,opsz,wght@0,9..40,400;0,9..40,500;0,9..40,600;0,9..40,700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body>
{% if is_impersonating %}
<div class="view-banner">
  <span>Viewing <strong>{{ viewed_name }}</strong>'s account &mdash; Read Only</span>
  <form action="/admin/exit-view" method="post" style="display:inline;margin:0">
    <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
    <button type="submit" class="view-banner-exit">Exit View</button>
  </form>
</div>
{% endif %}

<header class="site-header">
  <div class="header-inner">
    <a href="{{ '/admin' if (role == 'admin' and not is_impersonating) else '/' }}" class="header-brand">
      <div class="brand-mark" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <rect x="3" y="5" width="18" height="14" rx="2"/>
          <path d="M7 10h10M7 14h4"/>
        </svg>
      </div>
      <div class="brand-copy">
        <div class="brand-row">
          <span class="brand-title">TaxiLog</span>
          <span class="brand-badge">v2</span>
        </div>
        {% if profile %}
        <div class="brand-sub">{{ profile.driver_name }}{% if profile.vehicle %} &middot; {{ profile.vehicle }}{% endif %}</div>
        {% elif role == "admin" %}
        <div class="brand-sub">Fleet Administrator</div>
        {% endif %}
      </div>
    </a>

    {% if user_id %}
    <nav class="desktop-nav" aria-label="Primary">
      {% if role == "admin" and not is_impersonating %}
      <a href="/admin" class="nav-pill {% if request.url.path == '/admin' %}active{% endif %}">Admin Dashboard</a>
      {% else %}
      <a href="/" class="nav-pill {% if request.url.path == '/' %}active{% endif %}">Daily Log</a>
      <button type="button" class="nav-pill" onclick="openShiftModal()">Shift</button>
      <button type="button" class="nav-pill" onclick="openExpenseModal()">Expenses</button>
      <button type="button" class="nav-pill" onclick="openReportModal()">Reports</button>
      <a href="/debrief" class="nav-pill {% if request.url.path == '/debrief' %}active{% endif %}">Debrief</a>
      {% if not is_impersonating %}
      <button type="button" class="nav-pill" onclick="openModal('backupModal')">Backup</button>
      <a href="/setup" class="nav-pill {% if request.url.path == '/setup' %}active{% endif %}">Setup</a>
      {% endif %}
      {% endif %}
    </nav>

    <div class="header-actions">
      {% if role != "admin" or is_impersonating %}
        {% if request.url.path == '/' and not is_impersonating %}
        <button type="button" class="btn btn-asphalt btn-sm" onclick="openPickupDrawer()">
          <svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
          <span>New Pickup</span>
        </button>
        {% endif %}
      {% endif %}
      <form action="/logout" method="post" style="margin:0">
        <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
        <button type="submit" class="btn btn-ghost btn-sm">Sign Out</button>
      </form>
    </div>
    {% endif %}
  </div>
</header>

<main class="site-main">{% block content %}{% endblock %}</main>

{% if user_id and (role != "admin" or is_impersonating) %}
<nav class="mobile-bar" aria-label="Mobile Navigation">
  <a href="/" class="mob-item {% if request.url.path == '/' %}active{% endif %}">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="9" y="3" width="6" height="4" rx="1"/></svg>
    <span>Log</span>
  </a>
  <button type="button" class="mob-item" onclick="openShiftModal()">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
    <span>Shift</span>
  </button>
  <button type="button" class="mob-item" onclick="openExpenseModal()">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="1" x2="12" y2="23"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/></svg>
    <span>Expenses</span>
  </button>
  <button type="button" class="mob-item" onclick="openReportModal()">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>
    <span>Reports</span>
  </button>
  <a href="/debrief" class="mob-item {% if request.url.path == '/debrief' %}active{% endif %}">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>
    <span>Debrief</span>
  </a>
  {% if not is_impersonating %}
  <a href="/setup" class="mob-item {% if request.url.path == '/setup' %}active{% endif %}">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
    <span>Setup</span>
  </a>
  {% endif %}
</nav>
{% endif %}

<!-- Report Modal -->
<div id="reportModal" class="modal-overlay" style="display:none">
  <div class="modal-box modal-wide">
    <div class="modal-header">
      <h2>Earnings Report</h2>
      <button type="button" class="modal-close" onclick="closeModal('reportModal')" aria-label="Close">&times;</button>
    </div>
    <div class="modal-body">
      <div class="report-controls">
        <div class="row-2">
          <div class="field-group"><label class="field-label">From Date</label><input type="date" id="rptFrom" class="field-input mono"></div>
          <div class="field-group"><label class="field-label">To Date</label><input type="date" id="rptTo" class="field-input mono"></div>
        </div>
        <div class="btn-group">
          <button type="button" class="btn btn-asphalt" onclick="generateReport()">Generate Report</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="downloadReportCSV()">Export CSV</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="downloadReportPDF()">Export PDF</button>
        </div>
      </div>
      <div id="reportOutput" class="report-output mt-4"></div>
    </div>
  </div>
</div>

<!-- Backup & Restore Modal -->
<div id="backupModal" class="modal-overlay" style="display:none">
  <div class="modal-box">
    <div class="modal-header">
      <h2>Backup &amp; Production Import</h2>
      <button type="button" class="modal-close" onclick="closeModal('backupModal')" aria-label="Close">&times;</button>
    </div>
    <div class="modal-body">
      <div class="section-label">Full Backup</div>
      <p class="help-copy">Downloads a single ZIP containing pickups, customers, expenses, shifts, and profile.</p>
      <div class="btn-group mb-4">
        <a href="/api/backup/all" class="btn btn-asphalt" download>Download Full Backup ZIP</a>
      </div>

      <div class="section-label">Import Production Backup (ZIP)</div>
      <div class="notice-warn">Restores all data from a TaxiLog backup ZIP (including v1 production exports). Overwrites current account data.</div>
      <div class="inline-upload mb-4">
        <input type="file" id="restoreZip" accept=".zip" class="field-input">
        <button type="button" class="btn btn-cab" onclick="restoreFromZip()">Restore ZIP</button>
      </div>

      <hr class="divider">
      <div class="section-label">Individual JSON Files</div>
      <div class="btn-group mb-4">
        <a href="/api/backup/pickups" class="btn btn-ghost btn-sm" download>Pickups</a>
        <a href="/api/backup/customers" class="btn btn-ghost btn-sm" download>Customers</a>
        <a href="/api/backup/expenses" class="btn btn-ghost btn-sm" download>Expenses</a>
        <a href="/api/backup/shifts" class="btn btn-ghost btn-sm" download>Shifts</a>
        <a href="/api/backup/profile" class="btn btn-ghost btn-sm" download>Profile</a>
      </div>

      <div class="section-label">Restore Individual JSON</div>
      <div class="restore-row"><span class="restore-label">Pickups</span><input type="file" id="restorePickups" accept=".json"><button type="button" class="btn btn-sm btn-ghost" onclick="restoreFile('pickups')">Restore</button></div>
      <div class="restore-row"><span class="restore-label">Customers</span><input type="file" id="restoreCustomers" accept=".json"><button type="button" class="btn btn-sm btn-ghost" onclick="restoreFile('customers')">Restore</button></div>
      <div class="restore-row"><span class="restore-label">Expenses</span><input type="file" id="restoreExpenses" accept=".json"><button type="button" class="btn btn-sm btn-ghost" onclick="restoreFile('expenses')">Restore</button></div>
      <div class="restore-row"><span class="restore-label">Shifts</span><input type="file" id="restoreShifts" accept=".json"><button type="button" class="btn btn-sm btn-ghost" onclick="restoreFile('shifts')">Restore</button></div>
      <div class="restore-row"><span class="restore-label">Profile</span><input type="file" id="restoreProfile" accept=".json"><button type="button" class="btn btn-sm btn-ghost" onclick="restoreFile('profile')">Restore</button></div>

      <hr class="divider">
      <div class="section-label danger-label">Danger Zone</div>
      <button type="button" class="btn btn-danger btn-sm" id="btnDelAllInit" onclick="showInlineDeleteAll()">Delete All Pickups &amp; Customers</button>
      <div id="delAllConfirmBox" class="inline-confirm" style="display:none">
        <span>Erase all pickups &amp; customers for this account?</span>
        <div class="btn-group mt-2">
          <button type="button" class="btn btn-danger btn-sm" onclick="confirmDeleteAllDriver()">Yes, Erase All</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="hideInlineDeleteAll()">Cancel</button>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- Map Modal -->
<div id="mapModal" class="modal-overlay" style="display:none">
  <div class="modal-box modal-wide">
    <div class="modal-header">
      <h2>Directions</h2>
      <button type="button" class="modal-close" onclick="closeModal('mapModal')" aria-label="Close">&times;</button>
    </div>
    <div class="modal-body" id="mapModalBody"></div>
  </div>
</div>

<!-- Expense Modal -->
<div id="expenseModal" class="modal-overlay" style="display:none">
  <div class="modal-box">
    <div class="modal-header">
      <h2>Daily Expenses</h2>
      <button type="button" class="modal-close" onclick="closeModal('expenseModal')" aria-label="Close">&times;</button>
    </div>
    <div class="modal-body">
      <form id="expenseForm" onsubmit="submitExpense(event)">
        <div class="row-2">
          <div class="field-group">
            <label class="field-label">Date <span class="required">*</span></label>
            <input type="date" id="exp_date" class="field-input mono" required onchange="loadExpenses()">
          </div>
          {% if not is_impersonating %}
          <div class="field-group">
            <label class="field-label">Amount ($) <span class="required">*</span></label>
            <input type="number" id="exp_amount" class="field-input mono" step="0.01" min="0" required placeholder="0.00">
          </div>
          {% endif %}
        </div>
        {% if not is_impersonating %}
        <div class="field-group">
          <label class="field-label">Category <span class="required">*</span></label>
          <select id="exp_category" class="field-input" required>
            <option value="">Select category</option>
            <option>Gate Fee</option><option>Fuel</option><option>Tolls</option>
            <option>Maintenance</option><option>Car Wash</option>
            <option>Insurance</option><option>Phone</option><option>Other</option>
          </select>
        </div>
        <div class="field-group">
          <label class="field-label">Notes</label>
          <input type="text" id="exp_notes" class="field-input" placeholder="Optional">
        </div>
        <button type="submit" class="btn btn-asphalt btn-full">Add Expense</button>
        {% endif %}
      </form>
      <div id="expenseList" class="expense-list mt-4"></div>
      <div id="expenseTotalBar" class="expense-total-bar" style="display:none">
        <span class="expense-total-label">Day Total Expenses</span>
        <span id="expenseTotalVal" class="expense-total-val mono">$0.00</span>
      </div>
    </div>
  </div>
</div>

<!-- Shift Modal -->
<div id="shiftModal" class="modal-overlay" style="display:none">
  <div class="modal-box">
    <div class="modal-header">
      <h2>Shift Log</h2>
      
      <button type="button" class="modal-close" onclick="closeModal('shiftModal')" aria-label="Close">&times;</button>
    </div>
    <div class="modal-body">
      <form id="shiftForm" onsubmit="submitShift(event)">
        <div class="field-group">
          <label class="field-label">Date <span class="required">*</span></label>
          <input type="date" id="sh_date" class="field-input mono" required onchange="loadShift()">
        </div>
        {% if not is_impersonating %}
        <div class="row-2">
          <div class="field-group">
            <label class="field-label">Start Time</label>
            <input type="text" id="sh_start" class="field-input mono clk-input" placeholder="--:-- AM" readonly onclick="openClockPicker(this)">
          </div>
          <div class="field-group">
            <label class="field-label">End Time</label>
            <input type="text" id="sh_end" class="field-input mono clk-input" placeholder="--:-- AM" readonly onclick="openClockPicker(this)">
          </div>
        </div>
        <div class="row-2">
          <div class="field-group">
            <label class="field-label">Odometer Start</label>
            <input type="number" id="sh_odo_start" class="field-input mono" step="1" min="0" placeholder="Miles" oninput="calcShiftStats()">
          </div>
          <div class="field-group">
            <label class="field-label">Odometer End</label>
            <input type="number" id="sh_odo_end" class="field-input mono" step="1" min="0" placeholder="Miles" oninput="calcShiftStats()">
          </div>
        </div>
        <div id="shiftStatsBar" class="shift-stats-bar" style="display:none">
          <div class="shift-stat"><div class="shift-stat-label">Miles Driven</div><div class="shift-stat-val mono" id="shiftMilesVal">0</div></div>
          <div class="shift-stat"><div class="shift-stat-label">Hours on Shift</div><div class="shift-stat-val mono" id="shiftHoursVal">0.0</div></div>
        </div>
        <div class="field-group">
          <label class="field-label">Notes</label>
          <input type="text" id="sh_notes" class="field-input" placeholder="Optional">
        </div>
        <button type="submit" class="btn btn-asphalt btn-full">Save Shift</button>
        {% endif %}
      </form>
      <div id="shiftSaved" class="shift-saved mt-4" style="display:none"></div>
    </div>
  </div>
</div>

<div id="toast" class="toast" style="display:none"></div>
<script src="/static/js/wakeup.js"></script>
<script src="/static/js/app.js"></script>
{% block extra_js %}{% endblock %}
</body>
</html>
"""

INDEX_HTML = r"""{% extends "base.html" %}
{% block title %}Daily Log &ndash; TaxiLog{% endblock %}
{% block content %}
<div class="ledger-wrap">

  <!-- Date Bar + KPI Strip -->
  <section class="panel kpi-panel">
    <div class="date-bar">
      <div class="date-nav">
        <button type="button" class="icon-btn" onclick="shiftLogDate(-1)" aria-label="Previous day">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><polyline points="15 18 9 12 15 6"/></svg>
        </button>
        <input type="date" id="logDate" class="field-input mono date-input" value="{{ today }}" onchange="loadDailyLog()">
        <button type="button" class="icon-btn" onclick="shiftLogDate(1)" aria-label="Next day">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><polyline points="9 18 15 12 9 6"/></svg>
        </button>
        <button type="button" class="btn btn-ghost btn-sm" onclick="setLogToday()">Today</button>
      </div>
      <div class="date-pills">
        <span class="meta-pill" id="payModePill">{{ profile.pay_mode|capitalize if profile else 'Standard' }}</span>
        <span class="meta-pill mono" id="shiftPill" style="display:none"></span>
      </div>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">Driver Earnings</div>
        <div class="kpi-val kpi-green mono" id="kpiEarnings">$0.00</div>
        <div class="kpi-sub">Take-home after expenses</div>
      </div>
      <div class="kpi-card" id="kpiOwedCard">
        <div class="kpi-label" id="kpiOwedLabel">Owed Driver</div>
        <div class="kpi-val mono" id="kpiOwed">$0.00</div>
        <div class="kpi-sub" id="kpiOwedSub">Company settlement</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Gross Fares</div>
        <div class="kpi-val mono" id="kpiGross">$0.00</div>
        <div class="kpi-sub" id="kpiCount">0 pickups</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Day Expenses</div>
        <div class="kpi-val kpi-red mono" id="kpiExpenses">$0.00</div>
        <button type="button" class="link-btn" onclick="openExpenseModal()">Manage expenses</button>
      </div>
    </div>
  </section>

  <!-- Main Two-Column Ledger -->
  <div class="workspace-grid">
    <div class="workspace-main">

      {% if ask_enabled and not is_impersonating %}
      <section class="panel">
        <div class="panel-header">
          <div class="panel-title">Quick Entry</div>
          <span class="panel-hint">Type or dictate &mdash; opens form for review</span>
        </div>
        <div class="panel-body">
          <div class="quick-row">
            <textarea id="quickText" class="field-input" rows="2" placeholder="Pickup at 125 W. 3rd at 10:00, going to Palo Alto"></textarea>
            <div class="quick-actions">
              <button type="button" class="btn btn-cab" onclick="parseQuickEntry()">Parse into Form</button>
              <button type="button" class="btn btn-ghost btn-sm" onclick="clearQuickEntry()">Clear</button>
              <span id="quickStatus" class="status-text"></span>
            </div>
          </div>
        </div>
      </section>
      {% endif %}

      <section class="panel">
        <div class="panel-header">
          <div class="panel-title">Dispatch Log</div>
          <div class="panel-header-right">
            <span class="mono panel-hint" id="logCountBadge">0 entries</span>
            {% if not is_impersonating %}
            <button type="button" class="btn btn-asphalt btn-sm" onclick="openPickupDrawer()">+ New Pickup</button>
            {% endif %}
          </div>
        </div>
        <div id="logList" class="ledger-list"><p class="empty-msg">Loading pickups&hellip;</p></div>
      </section>
    </div>

    <aside class="workspace-side">
      <section class="panel">
        <div class="panel-header">
          <div class="panel-title">Payment Breakdown</div>
        </div>
        <div class="panel-body">
          <table class="bd-table">
            <thead>
              <tr><th>Method</th><th class="num">Meter</th><th class="num">Tips</th></tr>
            </thead>
            <tbody class="mono">
              <tr>
                <td class="sans"><span class="dot dot-cash"></span>Cash</td>
                <td class="num" id="bdMeterCash">$0.00</td>
                <td class="num muted" id="bdTipCash">$0.00</td>
              </tr>
              <tr>
                <td class="sans"><span class="dot dot-credit"></span>Credit</td>
                <td class="num" id="bdMeterCredit">$0.00</td>
                <td class="num muted" id="bdTipCredit">$0.00</td>
              </tr>
              <tr>
                <td class="sans"><span class="dot dot-voucher"></span>Voucher</td>
                <td class="num" id="bdMeterVoucher">$0.00</td>
                <td class="num muted" id="bdTipVoucher">$0.00</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      {% if ask_enabled %}
      <section class="panel">
        <div class="panel-header">
          <div class="panel-title">Ask About Your Data</div>
        </div>
        <div class="panel-body">
          <div class="row-2">
            <div class="field-group"><label class="field-label">From</label><input type="date" id="askFrom" class="field-input mono"></div>
            <div class="field-group"><label class="field-label">To</label><input type="date" id="askTo" class="field-input mono"></div>
          </div>
          <div class="field-group">
            <label class="field-label">Question</label>
            <textarea id="askQuestion" class="field-input" rows="2" placeholder="e.g. What percentage of my pickups are voucher runs?"></textarea>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-asphalt btn-sm" onclick="submitAsk()">Ask</button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="clearAsk()">Clear</button>
          </div>
          <div id="askResult" class="ask-result" style="display:none">
            <div id="askAnswer" class="ask-answer"></div>
          </div>
        </div>
      </section>
      {% endif %}
    </aside>
  </div>
</div>

<!-- Slide-Over Drawer: New / Edit Pickup -->
<div id="drawerBackdrop" class="drawer-backdrop" style="display:none" onclick="closePickupDrawer()"></div>
<aside id="pickupDrawer" class="drawer" aria-hidden="true">
  <div class="drawer-header">
    <h2 id="drawerTitle">New Pickup</h2>
    <button type="button" class="modal-close" onclick="closePickupDrawer()" aria-label="Close">&times;</button>
  </div>
  <form id="pickupForm" class="drawer-body" autocomplete="off" onsubmit="submitPickup(event)">
    <input type="hidden" id="edit_pickup_id" value="">
    <div class="row-2">
      <div class="field-group">
        <label class="field-label">Date <span class="required">*</span></label>
        <input type="date" id="pickup_date" name="pickup_date" class="field-input mono" required value="{{ today }}">
      </div>
      <div class="field-group">
        <label class="field-label">Time <span class="required">*</span></label>
        <input type="text" id="pickup_time" name="pickup_time" class="field-input mono clk-input" required placeholder="--:-- AM" readonly onclick="openClockPicker(this)">
      </div>
    </div>

    <div class="field-group autocomplete-wrap">
      <label class="field-label">Street Address <span class="required">*</span></label>
      <input type="text" id="street_address" name="street_address" class="field-input" required placeholder="123 Main St" oninput="suggestCustomers(this,'address')">
      <div class="autocomplete-list" id="ac-address"></div>
    </div>

    <div class="row-2">
      <div class="field-group">
        <label class="field-label">City</label>
        <input type="text" id="city" name="city" class="field-input" placeholder="City">
      </div>
      <div class="field-group autocomplete-wrap">
        <label class="field-label">Phone</label>
        <input type="tel" id="phone_number" name="phone_number" class="field-input mono" placeholder="(555) 555-5555" oninput="suggestCustomers(this,'phone')" onblur="lookupByPhone()">
        <div class="autocomplete-list" id="ac-phone"></div>
      </div>
    </div>

    <div class="field-group autocomplete-wrap">
      <label class="field-label">Customer Name</label>
      <input type="text" id="customer_name" name="customer_name" class="field-input" placeholder="Full name" oninput="suggestCustomers(this,'name')">
      <div class="autocomplete-list" id="ac-name"></div>
    </div>

    <div class="field-group">
      <label class="field-label">Destination <span class="required">*</span></label>
      <input type="text" id="destination_address" name="destination_address" class="field-input" required placeholder="Drop-off location">
    </div>

    <hr class="divider">

    <div class="row-2">
      <div class="field-group">
        <label class="field-label">Meter Total ($)</label>
        <input type="number" id="meter_total" name="meter_total" class="field-input mono" step="0.01" min="0" placeholder="0.00" oninput="updateCalcTotal()">
      </div>
      <div class="field-group">
        <label class="field-label">Payment</label>
        <select id="payment_method" name="payment_method" class="field-input">
          <option value="">Select</option><option>Cash</option><option>Credit</option><option>Voucher</option>
        </select>
      </div>
    </div>

    <div class="row-2">
      <div class="field-group">
        <label class="field-label">Tip ($)</label>
        <input type="number" id="tip" name="tip" class="field-input mono" step="0.01" min="0" placeholder="0.00" oninput="updateCalcTotal();autoTipPm()">
      </div>
      <div class="field-group">
        <label class="field-label">Tip Payment</label>
        <select id="tip_payment_method" name="tip_payment_method" class="field-input">
          <option value="">Select</option><option>Cash</option><option>Credit</option><option>Voucher</option>
        </select>
      </div>
    </div>

    <div class="field-group">
      <button type="button" class="link-btn" onclick="toggleSecondTip()">+ Split / 2nd Tip</button>
      <div id="tip2Wrap" class="row-2 mt-2" style="display:none">
        <div class="field-group" style="margin-bottom:0">
          <label class="field-label">2nd Tip ($)</label>
          <input type="number" id="tip2" name="tip2" class="field-input mono" step="0.01" min="0" placeholder="0.00" oninput="updateCalcTotal()">
        </div>
        <div class="field-group" style="margin-bottom:0">
          <label class="field-label">2nd Tip Pay</label>
          <select id="tip2_payment_method" name="tip2_payment_method" class="field-input">
            <option value="">Select</option><option>Cash</option><option>Credit</option><option>Voucher</option>
          </select>
        </div>
      </div>
    </div>

    <div class="calc-total-bar">
      <span class="calc-total-label">Calculated Total</span>
      <span id="calcTotal" class="calc-total-value mono">$0.00</span>
    </div>

    <div class="btn-group">
      <button type="submit" class="btn btn-cab" style="flex:1" id="submitPickupBtn">Record Pickup</button>
      <button type="button" class="btn btn-ghost" onclick="closePickupDrawer()">Cancel</button>
    </div>
  </form>
</aside>
{% endblock %}

{% block extra_js %}
<script>const GMAPS_KEY={{ (google_maps_key or "") | tojson }}; const IS_READONLY={{ 'true' if is_impersonating else 'false' }};</script>
<script>
  (function(){
    const local = localTodayISO();
    document.getElementById('pickup_date').value = local;
    document.getElementById('logDate').value = local;
    setDefaultPickupTime();
  })();
  loadDailyLog();
</script>
{% endblock %}
"""

DEBRIEF_HTML = r"""{% extends "base.html" %}
{% block title %}Debrief &ndash; TaxiLog{% endblock %}
{% block content %}
<div class="narrow-wrap">
  <section class="panel">
    <div class="panel-header">
      <div class="panel-title">Shift Debrief</div>
      <span class="panel-hint">Pre-computed period analysis</span>
    </div>
    <div class="panel-body">
      {% if not ask_enabled %}
      <p class="empty-msg">AI debrief is not configured. Configure an AI provider (Claude or Gemini) in the Admin Dashboard to enable.</p>
      {% else %}
      <div class="debrief-periods">
        <button type="button" class="period-btn active" data-period="day" onclick="setPeriod(this)">Today</button>
        <button type="button" class="period-btn" data-period="week" onclick="setPeriod(this)">This Week</button>
        <button type="button" class="period-btn" data-period="month" onclick="setPeriod(this)">This Month</button>
        <button type="button" class="period-btn" data-period="custom" onclick="setPeriod(this)">Custom</button>
      </div>
      <div class="row-2" id="debriefCustom" style="display:none;margin-bottom:14px">
        <div class="field-group"><label class="field-label">From</label><input type="date" id="debriefStart" class="field-input mono"></div>
        <div class="field-group"><label class="field-label">To</label><input type="date" id="debriefEnd" class="field-input mono" value="{{ today }}"></div>
      </div>
      <button type="button" class="btn btn-asphalt btn-full" id="debriefGo" onclick="generateDebrief(0)">Generate Debrief</button>
      <div id="debriefLoading" style="display:none;text-align:center;padding:28px 0">
        <span class="spinner"></span>
        <div class="debrief-loading-msg">Analyzing your shifts&hellip;</div>
      </div>
      <div id="debriefResult" style="display:none;margin-top:18px">
        <div class="debrief-md" id="debriefText"></div>
        <div class="debrief-footer">
          <span id="debriefMeta" class="mono"></span>
          <span class="cached-badge" id="debriefCached" style="display:none">cached</span>
          <button type="button" class="btn btn-ghost btn-sm" id="debriefRegen" style="display:none" onclick="generateDebrief(1)">Regenerate</button>
        </div>
      </div>
      {% endif %}
    </div>
  </section>
</div>
{% endblock %}

{% block extra_js %}
<script>const IS_READONLY={{ 'true' if is_impersonating else 'false' }};</script>
<script>
  (function(){
    const local = localTodayISO();
    const endEl = document.getElementById('debriefEnd');
    if(endEl) endEl.value = local;
    const startEl = document.getElementById('debriefStart');
    if(startEl && !startEl.value) startEl.value = local;
  })();
</script>
{% endblock %}
"""

SETUP_HTML = r"""{% extends "base.html" %}
{% block title %}Setup &ndash; TaxiLog{% endblock %}
{% block content %}
<div class="narrow-wrap space-y">
  <section class="panel">
    <div class="panel-header">
      <div class="panel-title">Driver Profile &amp; Payment Formula</div>
    </div>
    <div class="panel-body">
      <form action="/setup" method="post">
        <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
        <div class="row-2">
          <div class="field-group">
            <label class="field-label">Driver Name <span class="required">*</span></label>
            <input type="text" name="driver_name" class="field-input" required value="{{ profile.driver_name if profile else '' }}" placeholder="Your full name">
          </div>
          <div class="field-group">
            <label class="field-label">Vehicle / Cab #</label>
            <input type="text" name="vehicle" class="field-input" value="{{ profile.vehicle if profile else '' }}" placeholder="e.g. Cab #42">
          </div>
        </div>
        <div class="row-2">
          <div class="field-group">
            <label class="field-label">Phone</label>
            <input type="tel" name="phone" class="field-input mono" value="{{ profile.phone if profile else '' }}" placeholder="(555) 555-5555">
          </div>
          <div class="field-group">
            <label class="field-label">Payment Mode</label>
            <select name="pay_mode" id="pay_mode_sel" class="field-input" onchange="togglePayFields()">
              <option value="standard"   {% if not profile or profile.get('pay_mode','standard')=='standard'   %}selected{% endif %}>Standard (split formula)</option>
              <option value="gate"       {% if profile and profile.get('pay_mode')=='gate'       %}selected{% endif %}>Flat Daily Gate Fee</option>
              <option value="commission" {% if profile and profile.get('pay_mode')=='commission' %}selected{% endif %}>Meter Commission Split</option>
              <option value="owner"      {% if profile and profile.get('pay_mode')=='owner'      %}selected{% endif %}>Owner-Operator (keep all)</option>
            </select>
          </div>
        </div>

        <div id="gateField" class="field-group" style="display:none">
          <label class="field-label">Daily Gate Fee ($)</label>
          <input type="number" name="gate_fee" class="field-input mono" step="0.01" min="0" value="{{ profile.gate_fee if profile and profile.gate_fee else '' }}" placeholder="120.00">
        </div>
        <div id="commField" class="field-group" style="display:none">
          <label class="field-label">Company % of Meter</label>
          <input type="number" name="company_pct" class="field-input mono" step="0.1" min="0" max="100" value="{{ profile.company_pct if profile and profile.company_pct else '' }}" placeholder="50">
        </div>
        <div id="payModeExplain" class="formula-box mono"></div>

        {% if profile %}
        <div class="field-group mt-4">
          <label class="field-label">Effective Date (if changing pay mode or rate)</label>
          <input type="date" name="effective_date" id="pay_effective_date" class="field-input mono" style="max-width:220px">
          <span class="panel-hint">Past dates keep their original pay settings. Unchanged if you only edit profile details.</span>
        </div>
        {% endif %}

        <div class="field-group mt-4">
          <label class="field-label">Common Places &amp; Shorthand (Quick Entry)</label>
          <textarea name="places" class="field-input mono" rows="4" placeholder="what you say = what goes in the address field">{{ profile.places if profile and profile.places else '' }}</textarea>
        </div>
        <button type="submit" class="btn btn-asphalt">Save Profile &amp; Continue</button>
      </form>
    </div>
  </section>

  {% if pay_history %}
  <section class="panel">
    <div class="panel-header">
      <div class="panel-title">Pay Rate History</div>
      <span class="panel-hint">Effective-dated rates used for reports</span>
    </div>
    <div class="table-scroll">
      <table class="data-table">
        <thead><tr><th>Effective Date</th><th>Mode</th><th>Rate</th>{% if pay_history|length > 1 %}<th class="num">Action</th>{% endif %}</tr></thead>
        <tbody>
        {% for h in pay_history %}
        <tr>
          <td class="mono">{{ 'Initial' if h.effective_date == '0000-01-01' else h.effective_date }}</td>
          <td><strong>{{ h.pay_mode|capitalize }}</strong></td>
          <td class="mono">
            {% if h.pay_mode == 'gate' %}${{ "%.2f"|format(h.gate_fee or 0) }}/day
            {% elif h.pay_mode == 'commission' %}{{ "%.1f"|format(h.company_pct if h.company_pct is not none else 50) }}% company
            {% elif h.pay_mode == 'owner' %}100% driver
            {% else %}50/50 split{% endif %}
          </td>
          {% if pay_history|length > 1 %}
          <td class="num">
            <form action="/setup/pay-history/delete" method="post" style="margin:0;display:inline">
              <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
              <input type="hidden" name="effective_date" value="{{ h.effective_date }}">
              <button type="submit" class="act-btn act-del">Remove</button>
            </form>
          </td>
          {% endif %}
        </tr>
        {% endfor %}
        </tbody>
      </table>
    </div>
  </section>
  {% endif %}

  <section class="panel">
    <div class="panel-header">
      <div class="panel-title">Production Backup &amp; Restore</div>
    </div>
    <div class="panel-body">
      <p class="help-copy">Import a backup ZIP exported from your production TaxiLog account, or download a backup of this account.</p>
      <div class="btn-group">
        <button type="button" class="btn btn-cab" onclick="openModal('backupModal')">Open Backup &amp; Import Tools</button>
      </div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-header">
      <div class="panel-title">Change Password</div>
    </div>
    <div class="panel-body">
      <div id="pwMsg" class="inline-msg" style="display:none"></div>
      <form id="pwForm" onsubmit="changePw(event)">
        <div class="field-group"><label class="field-label">Current Password</label><input type="password" id="pwCurrent" class="field-input" autocomplete="current-password" required></div>
        <div class="row-2">
          <div class="field-group"><label class="field-label">New Password</label><input type="password" id="pwNew" class="field-input" autocomplete="new-password" minlength="6" required></div>
          <div class="field-group"><label class="field-label">Confirm Password</label><input type="password" id="pwConfirm" class="field-input" autocomplete="new-password" minlength="6" required></div>
        </div>
        <button type="submit" class="btn btn-ghost">Update Password</button>
      </form>
    </div>
  </section>
</div>
{% endblock %}

{% block extra_js %}
<script>
const _explains = {
  standard:   '((Credit Meter + Voucher Meter) - Cash Meter) / 2 + Credit Tips + Voucher Tips',
  gate:       '(Credit Meter + Voucher Meter) / 2 + Credit Tips + Voucher Tips - Daily Gate Fee',
  commission: 'Meter Total * (1 - Company%) + All Tips',
  owner:      'Grand Total (100% of fares and tips)'
};
function togglePayFields(){
  const mode = document.getElementById('pay_mode_sel').value;
  document.getElementById('gateField').style.display = mode === 'gate' ? '' : 'none';
  document.getElementById('commField').style.display = mode === 'commission' ? '' : 'none';
  document.getElementById('payModeExplain').textContent = _explains[mode] || '';
}
togglePayFields();
(function(){
  const eff = document.getElementById('pay_effective_date');
  if(eff && !eff.value && typeof localTodayISO === 'function') eff.value = localTodayISO();
})();

async function changePw(e){
  e.preventDefault();
  const cur=document.getElementById('pwCurrent').value;
  const nw=document.getElementById('pwNew').value;
  const cf=document.getElementById('pwConfirm').value;
  const msg=document.getElementById('pwMsg');
  if(nw!==cf){showInlineMsg(msg,'Passwords do not match.',true);return;}
  const r=await fetch('/api/change-password',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({current_password:cur,new_password:nw})});
  const d=await r.json();
  if(r.ok){showInlineMsg(msg,'Password updated.',false);document.getElementById('pwForm').reset();}
  else{showInlineMsg(msg,d.detail||'Error updating password.',true);}
}
function showInlineMsg(el,text,isErr){
  el.style.display='block';
  el.className='inline-msg '+(isErr?'inline-msg-err':'inline-msg-ok');
  el.textContent=text;
}
</script>
{% endblock %}
"""

LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Sign In &ndash; TaxiLog</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@500;600&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body class="auth-body">
<div class="auth-card">
  <div class="auth-brand">
    <div class="brand-mark">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 10h10M7 14h4"/></svg>
    </div>
    <span class="brand-title" style="font-size:18px">TaxiLog</span>
    <span class="brand-badge">v2</span>
  </div>
  <h1 class="auth-title">Sign in</h1>
  <p class="auth-sub">Daily dispatch and earnings ledger</p>
  {% if success %}<div class="inline-msg inline-msg-ok">{{ success }}</div>{% endif %}
  {% if error %}<div class="inline-msg inline-msg-err">{{ error }}</div>{% endif %}
  <form action="/login" method="post">
    <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
    <div class="field-group"><label class="field-label">Username</label><input type="text" name="username" class="field-input" required autofocus autocomplete="username"></div>
    <div class="field-group"><label class="field-label">Password</label><input type="password" name="password" class="field-input" required autocomplete="current-password"></div>
    <button type="submit" class="btn btn-asphalt btn-full mt-2">Sign In</button>
  </form>
  {% if allow_register %}
  <p class="auth-foot">New driver? <a href="/register" class="auth-link">Create an account</a></p>
  {% endif %}
</div>
<script src="/static/js/wakeup.js"></script>
</body>
</html>
"""

REGISTER_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Create Account &ndash; TaxiLog</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@500;600&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body class="auth-body">
<div class="auth-card">
  <div class="auth-brand">
    <div class="brand-mark">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 10h10M7 14h4"/></svg>
    </div>
    <span class="brand-title" style="font-size:18px">TaxiLog</span>
    <span class="brand-badge">v2</span>
  </div>
  <h1 class="auth-title">Create account</h1>
  <p class="auth-sub">{% if is_first %}Set up the first driver account{% else %}Register a new driver{% endif %}</p>
  {% if error %}<div class="inline-msg inline-msg-err">{{ error }}</div>{% endif %}
  <form action="/register" method="post">
    <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
    <div class="field-group"><label class="field-label">Username *</label><input type="text" name="username" class="field-input" required autofocus autocomplete="username"></div>
    <div class="field-group"><label class="field-label">Password *</label><input type="password" name="password" class="field-input" required minlength="6" autocomplete="new-password"></div>
    <div class="field-group"><label class="field-label">Confirm Password *</label><input type="password" name="confirm" class="field-input" required minlength="6" autocomplete="new-password"></div>
    <button type="submit" class="btn btn-asphalt btn-full mt-2">Create Account</button>
  </form>
  <p class="auth-foot">Already registered? <a href="/login" class="auth-link">Sign in</a></p>
</div>
<script src="/static/js/wakeup.js"></script>
</body>
</html>
"""

ADMIN_REGISTER_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Create Admin &ndash; TaxiLog</title>
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body class="auth-body">
<div class="auth-card">
  <h1 class="auth-title">Create Admin Account</h1>
  <p class="auth-sub">Requires the ADMIN_SECRET environment key</p>
  {% if error %}<div class="inline-msg inline-msg-err">{{ error }}</div>{% endif %}
  <form action="/admin/register" method="post">
    <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
    <div class="field-group"><label class="field-label">Username *</label><input type="text" name="username" class="field-input" required autofocus></div>
    <div class="field-group"><label class="field-label">Password *</label><input type="password" name="password" class="field-input" required minlength="6"></div>
    <div class="field-group"><label class="field-label">Confirm Password *</label><input type="password" name="confirm" class="field-input" required minlength="6"></div>
    <div class="field-group"><label class="field-label">Admin Secret *</label><input type="password" name="admin_secret" class="field-input" required autocomplete="off"></div>
    <button type="submit" class="btn btn-asphalt btn-full mt-2">Create Admin</button>
  </form>
  <p class="auth-foot"><a href="/login" class="auth-link">&larr; Back to Sign In</a></p>
</div>
<script src="/static/js/wakeup.js"></script>
</body>
</html>
"""

ADMIN_RESET_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Password Reset Link &ndash; TaxiLog</title>
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body class="auth-body">
<div class="auth-card">
  <h1 class="auth-title">Generate Reset Link</h1>
  <p class="auth-sub">One-time link valid for 1 hour</p>
  {% if error %}<div class="inline-msg inline-msg-err">{{ error }}</div>{% endif %}
  {% if reset_url %}
  <div class="inline-msg inline-msg-ok">
    <div>Copy and send to driver:</div>
    <textarea readonly onclick="this.select()" rows="3" class="field-input mono mt-2">{{ reset_url }}</textarea>
  </div>
  {% endif %}
  <form action="/admin/reset" method="post">
    <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
    <div class="field-group"><label class="field-label">Driver Username</label><input type="text" name="username" class="field-input" required autofocus></div>
    <button type="submit" class="btn btn-asphalt btn-full">Generate Link</button>
  </form>
  <p class="auth-foot"><a href="/admin" class="auth-link">&larr; Back to Admin</a></p>
</div>
<script src="/static/js/wakeup.js"></script>
</body>
</html>
"""

RESET_PASSWORD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Reset Password &ndash; TaxiLog</title>
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body class="auth-body">
<div class="auth-card">
  <h1 class="auth-title">Set New Password</h1>
  {% if error %}
  <div class="inline-msg inline-msg-err">{{ error }}</div>
  <p class="auth-foot"><a href="/login" class="auth-link">Return to Sign In</a></p>
  {% else %}
  {% if form_error %}<div class="inline-msg inline-msg-err">{{ form_error }}</div>{% endif %}
  <form action="/reset-password" method="post">
    <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
    <input type="hidden" name="token" value="{{ token }}">
    <div class="field-group"><label class="field-label">New Password</label><input type="password" name="new_password" class="field-input" required minlength="6" autofocus></div>
    <div class="field-group"><label class="field-label">Confirm Password</label><input type="password" name="new_password2" class="field-input" required minlength="6"></div>
    <button type="submit" class="btn btn-asphalt btn-full">Update Password</button>
  </form>
  {% endif %}
</div>
<script src="/static/js/wakeup.js"></script>
</body>
</html>
"""

ADMIN_HTML = r"""{% extends "base.html" %}
{% block title %}Admin Dashboard &ndash; TaxiLog{% endblock %}
{% block content %}
<div class="ledger-wrap">
  <div class="page-head">
    <h1>Fleet Overview</h1>
    <span class="mono panel-hint">{{ today_str }}</span>
  </div>

  {% if msg %}
  <div class="inline-msg {% if msg_type == 'ok' %}inline-msg-ok{% else %}inline-msg-err{% endif %}">{{ msg }}</div>
  {% endif %}

  {% if reset_url %}
  <section class="panel">
    <div class="panel-header"><div class="panel-title">Reset Link for {{ reset_for }} (1 hr)</div></div>
    <div class="panel-body">
      <textarea readonly onclick="this.select()" rows="2" class="field-input mono">{{ reset_url }}</textarea>
    </div>
  </section>
  {% endif %}

  <section class="panel kpi-panel">
    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label">Active Drivers</div><div class="kpi-val mono">{{ active_drivers|length }}</div></div>
      <div class="kpi-card"><div class="kpi-label">Pickups Today</div><div class="kpi-val mono">{{ fleet_today.count }}</div></div>
      <div class="kpi-card"><div class="kpi-label">Gross Today</div><div class="kpi-val mono">${{ "%.2f"|format(fleet_today.grand_total) }}</div></div>
      <div class="kpi-card kpi-dark"><div class="kpi-label">Fleet Earnings Today</div><div class="kpi-val kpi-cab mono">${{ "%.2f"|format(fleet_today.driver_earnings) }}</div></div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-header"><div class="panel-title">Today's Driver Totals</div></div>
    {% if today_rows and fleet_today.count > 0 %}
    <div class="table-scroll">
      <table class="data-table">
        <thead><tr><th>Driver</th><th class="num">Pickups</th><th class="num">Meter</th><th class="num">Tips</th><th class="num">Gross</th><th class="num">Expenses</th><th class="num">Owed</th><th class="num">Earnings</th></tr></thead>
        <tbody class="mono">
        {% for r in today_rows %}
        <tr>
          <td class="sans"><strong>{{ r.driver_name }}</strong></td>
          <td class="num">{{ r.count }}</td>
          <td class="num">${{ "%.2f"|format(r.meter_total) }}</td>
          <td class="num">${{ "%.2f"|format(r.tip_total) }}</td>
          <td class="num">${{ "%.2f"|format(r.grand_total) }}</td>
          <td class="num kpi-red">${{ "%.2f"|format(r.expense_total) }}</td>
          <td class="num">${{ "%.2f"|format(r.owed_driver) }}</td>
          <td class="num kpi-green"><strong>${{ "%.2f"|format(r.driver_earnings) }}</strong></td>
        </tr>
        {% endfor %}
        </tbody>
        <tfoot class="mono">
        <tr class="total-row">
          <td class="sans">Fleet Total</td>
          <td class="num">{{ fleet_today.count }}</td>
          <td class="num">${{ "%.2f"|format(fleet_today.meter) }}</td>
          <td class="num">${{ "%.2f"|format(fleet_today.tips) }}</td>
          <td class="num">${{ "%.2f"|format(fleet_today.grand_total) }}</td>
          <td class="num kpi-red">${{ "%.2f"|format(fleet_today.expense_total) }}</td>
          <td class="num">${{ "%.2f"|format(fleet_today.owed_driver) }}</td>
          <td class="num kpi-green">${{ "%.2f"|format(fleet_today.driver_earnings) }}</td>
        </tr>
        </tfoot>
      </table>
    </div>
    {% else %}
    <p class="empty-msg">No pickups recorded today across the fleet.</p>
    {% endif %}
  </section>

  <section class="panel">
    <div class="panel-header"><div class="panel-title">Fleet Report</div></div>
    <div class="panel-body">
      <div class="fleet-filter">
        <div class="field-group"><label class="field-label">From</label><input type="date" id="frFrom" class="field-input mono"></div>
        <div class="field-group"><label class="field-label">To</label><input type="date" id="frTo" class="field-input mono"></div>
        <div class="btn-group">
          <button type="button" class="btn btn-asphalt" onclick="loadFleetReport()">Generate</button>
          <button type="button" class="btn btn-ghost" id="frPdfBtn" style="display:none" onclick="downloadFleetPDF()">Export PDF</button>
        </div>
      </div>
      <div id="frOutput" class="mt-4"></div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-header">
      <div class="panel-title">AI Engine &amp; Provider Settings</div>
      <span class="mono panel-hint">Active: <strong>{{ ai_provider|capitalize }}</strong></span>
    </div>
    <div class="panel-body">
      <p class="help-copy">Configure the AI engine for Quick Entry parsing, Ask About Your Data, and Shift Debrief. API keys are encrypted at rest with Fernet and strictly excluded from fleet backups.</p>

      <form action="/admin/ai-settings" method="post" id="aiSettingsForm">
        <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
        <div class="field-group">
          <label class="field-label">Active Provider</label>
          <select name="provider" id="aiProviderSelect" class="field-input">
            <option value="disabled" {% if ai_provider == 'disabled' %}selected{% endif %}>Disabled</option>
            <option value="claude" {% if ai_provider == 'claude' %}selected{% endif %}>Anthropic Claude</option>
            <option value="gemini" {% if ai_provider == 'gemini' %}selected{% endif %}>Google AI (Gemini)</option>
          </select>
        </div>

        <div class="mt-4" style="border-top:1px solid var(--hairline);padding-top:14px">
          <div class="section-label">Google AI (Gemini)</div>
          <p class="help-copy" style="margin-bottom:8px">Models: <code>gemini-3.5-flash-lite</code> (Quick Entry), <code>gemini-3.8-flash</code> (Ask &amp; Debrief)</p>
          <div class="row-2">
            <div class="field-group">
              <label class="field-label">API Key Status</label>
              <div class="mono" style="padding:6px 0">
                {% if has_gemini_key %}
                <span class="meta-pill" style="color:var(--cash);border-color:var(--cash)">Configured ({{ gemini_key_source }}: {{ gemini_key_masked }})</span>
                {% else %}
                <span class="meta-pill" style="color:var(--red);border-color:var(--red)">Not configured</span>
                {% endif %}
              </div>
            </div>
            <div class="field-group">
              <label class="field-label">Paste / Update Key</label>
              <input type="password" name="gemini_api_key" id="geminiApiKeyInput" class="field-input mono" placeholder="Paste Gemini API Key..." autocomplete="off">
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-ghost btn-sm" onclick="testAiConn('gemini')">Test Gemini Connection</button>
            {% if has_gemini_key %}
            <button type="submit" name="action" value="clear_gemini" class="btn btn-ghost btn-sm" onclick="return confirm('Clear stored Gemini API key?')">Clear Key</button>
            {% endif %}
            <span id="geminiTestStatus" class="mono" style="font-size:12px;margin-left:8px;align-self:center"></span>
          </div>
        </div>

        <div class="mt-4" style="border-top:1px solid var(--hairline);padding-top:14px">
          <div class="section-label">Anthropic Claude</div>
          <p class="help-copy" style="margin-bottom:8px">Models: <code>claude-opus-5</code> (Quick Entry), <code>claude-sonnet-4-6</code> (Ask &amp; Debrief)</p>
          <div class="row-2">
            <div class="field-group">
              <label class="field-label">API Key Status</label>
              <div class="mono" style="padding:6px 0">
                {% if has_claude_key %}
                <span class="meta-pill" style="color:var(--cash);border-color:var(--cash)">Configured ({{ claude_key_source }}: {{ claude_key_masked }})</span>
                {% else %}
                <span class="meta-pill" style="color:var(--red);border-color:var(--red)">Not configured</span>
                {% endif %}
              </div>
            </div>
            <div class="field-group">
              <label class="field-label">Paste / Update Key</label>
              <input type="password" name="claude_api_key" id="claudeApiKeyInput" class="field-input mono" placeholder="Paste Claude API Key..." autocomplete="off">
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-ghost btn-sm" onclick="testAiConn('claude')">Test Claude Connection</button>
            {% if has_claude_key %}
            <button type="submit" name="action" value="clear_claude" class="btn btn-ghost btn-sm" onclick="return confirm('Clear stored Claude API key?')">Clear Key</button>
            {% endif %}
            <span id="claudeTestStatus" class="mono" style="font-size:12px;margin-left:8px;align-self:center"></span>
          </div>
        </div>

        <div class="mt-4" style="border-top:1px solid var(--hairline);padding-top:14px">
          <button type="submit" name="action" value="save" class="btn btn-asphalt">Save AI Settings</button>
        </div>
      </form>
    </div>
  </section>

  <section class="panel">
    <div class="panel-header"><div class="panel-title">Fleet Backup &amp; Production Import</div></div>
    <div class="panel-body">
      <p class="help-copy">Export or restore a complete fleet backup ZIP (users.json + every driver's folder). Compatible with production v1 fleet backups.</p>
      <div class="btn-group mb-4">
        <a href="/api/admin/backup/all" class="btn btn-asphalt" download>Download Fleet Backup ZIP</a>
      </div>
      <div class="inline-upload">
        <input type="file" id="fleetRestoreInput" accept=".zip" class="field-input">
        <button type="button" class="btn btn-cab" onclick="restoreFleetBackup()">Restore Fleet ZIP</button>
      </div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-header"><div class="panel-title">Active Drivers</div></div>
    {% if active_drivers %}
    <div class="table-scroll">
      <table class="data-table">
        <thead><tr><th>Driver</th><th>Username</th><th>Joined</th><th>Actions</th></tr></thead>
        <tbody>
        {% for d in active_drivers %}
        <tr>
          <td><strong>{{ d.profile_name or '(no profile)' }}</strong></td>
          <td class="mono">{{ d.username }}</td>
          <td class="mono muted">{{ d.created_at[:10] }}</td>
          <td>
            <div class="btn-group">
              <form action="/admin/view/{{ d.id }}" method="post" style="margin:0"><input type="hidden" name="csrf_token" value="{{ csrf_token }}"><button type="submit" class="btn btn-ghost btn-sm">View</button></form>
              <form action="/admin/driver/{{ d.id }}/reset" method="post" style="margin:0"><input type="hidden" name="csrf_token" value="{{ csrf_token }}"><button type="submit" class="btn btn-ghost btn-sm">Reset PW</button></form>
              <form action="/admin/deactivate/{{ d.id }}" method="post" style="margin:0"><input type="hidden" name="csrf_token" value="{{ csrf_token }}"><button type="button" class="btn btn-ghost btn-sm" onclick="confirmFormBtn(this,'Confirm Deactivate')">Deactivate</button></form>
            </div>
          </td>
        </tr>
        {% endfor %}
        </tbody>
      </table>
    </div>
    {% else %}
    <p class="empty-msg">No active drivers yet.</p>
    {% endif %}
  </section>

  {% if inactive_drivers %}
  <section class="panel">
    <div class="panel-header"><div class="panel-title">Deactivated Accounts</div></div>
    <div class="table-scroll">
      <table class="data-table">
        <thead><tr><th>Username</th><th>Joined</th><th>Actions</th></tr></thead>
        <tbody>
        {% for d in inactive_drivers %}
        <tr>
          <td class="mono"><strong>{{ d.username }}</strong></td>
          <td class="mono muted">{{ d.created_at[:10] }}</td>
          <td>
            <div class="btn-group">
              <form action="/admin/reactivate/{{ d.id }}" method="post" style="margin:0"><input type="hidden" name="csrf_token" value="{{ csrf_token }}"><button type="submit" class="btn btn-ghost btn-sm">Reactivate</button></form>
              <form action="/admin/delete/{{ d.id }}" method="post" style="margin:0"><input type="hidden" name="csrf_token" value="{{ csrf_token }}"><button type="button" class="btn btn-danger btn-sm" onclick="confirmFormBtn(this,'Confirm Delete')">Delete Forever</button></form>
            </div>
          </td>
        </tr>
        {% endfor %}
        </tbody>
      </table>
    </div>
  </section>
  {% endif %}

  <section class="panel">
    <div class="panel-header"><div class="panel-title">Administrators</div></div>
    <div class="table-scroll">
      <table class="data-table">
        <thead><tr><th>Username</th><th>Joined</th><th>Actions</th></tr></thead>
        <tbody>
        {% for a in admins %}
        <tr>
          <td class="mono"><strong>{{ a.username }}</strong> {% if a.id == current_user_id %}<span class="muted">(you)</span>{% endif %}</td>
          <td class="mono muted">{{ a.created_at[:10] }}</td>
          <td>
            {% if a.id != current_user_id %}
            <form action="/admin/deactivate/{{ a.id }}" method="post" style="margin:0"><input type="hidden" name="csrf_token" value="{{ csrf_token }}"><button type="button" class="btn btn-ghost btn-sm" onclick="confirmFormBtn(this,'Confirm')">Deactivate</button></form>
            {% else %}<span class="muted">&mdash;</span>{% endif %}
          </td>
        </tr>
        {% endfor %}
        </tbody>
      </table>
    </div>
    <div class="panel-body" style="border-top:1px solid var(--hairline)">
      <button type="button" class="btn btn-ghost btn-sm" onclick="var p=document.getElementById('addAdminPanel');p.style.display=p.style.display==='none'?'block':'none'">+ Add Admin</button>
      <div id="addAdminPanel" style="display:none;margin-top:14px;max-width:340px">
        <form action="/admin/create-admin" method="post">
          <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
          <div class="field-group"><label class="field-label">Username *</label><input type="text" name="username" class="field-input" required></div>
          <div class="field-group"><label class="field-label">Password *</label><input type="password" name="password" class="field-input" required minlength="6"></div>
          <div class="field-group"><label class="field-label">Confirm *</label><input type="password" name="confirm" class="field-input" required minlength="6"></div>
          <button type="submit" class="btn btn-asphalt btn-sm">Create Admin</button>
        </form>
      </div>
    </div>
  </section>

  <section class="panel danger-panel">
    <div class="panel-header"><div class="panel-title danger-label">Danger Zone</div></div>
    <div class="panel-body">
      <p class="help-copy">Permanently deletes all driver accounts and all driver data. Admin accounts are preserved.</p>
      <button type="button" class="btn btn-danger btn-sm" onclick="document.getElementById('delConfirmPanel').style.display='block'">Delete Entire Driver Database</button>
      <div id="delConfirmPanel" style="display:none;margin-top:14px">
        <label class="field-label">Type DELETE to confirm</label>
        <input type="text" id="delConfirmInput" class="field-input mono mt-2" placeholder="DELETE" autocomplete="off" style="max-width:220px">
        <div class="btn-group mt-2">
          <button type="button" class="btn btn-danger btn-sm" onclick="confirmDeleteAll()">Confirm Delete</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="document.getElementById('delConfirmPanel').style.display='none'">Cancel</button>
        </div>
      </div>
    </div>
  </section>
</div>
{% endblock %}

{% block extra_js %}
<script>
function confirmFormBtn(btn, label){
  if(btn.dataset.armed==='1'){ btn.closest('form').submit(); return; }
  btn.dataset.armed='1';
  const orig=btn.textContent;
  btn.textContent=label;
  btn.classList.add('btn-danger');
  setTimeout(()=>{ btn.dataset.armed=''; btn.textContent=orig; btn.classList.remove('btn-danger'); }, 4000);
}
async function loadFleetReport(){
  const from=document.getElementById('frFrom').value, to=document.getElementById('frTo').value;
  const out=document.getElementById('frOutput');
  out.innerHTML='<p class="help-copy">Loading&hellip;</p>';
  const p=new URLSearchParams(); if(from)p.set('from_date',from); if(to)p.set('to_date',to);
  const r=await fetch('/api/admin/fleet-report?'+p);
  if(!r.ok){ out.innerHTML='<p class="danger-label">Error loading report.</p>'; return; }
  const d=await r.json();
  if(!d.drivers.length){ out.innerHTML='<p class="empty-msg">No data for this period.</p>'; document.getElementById('frPdfBtn').style.display='none'; return; }
  let rows=d.drivers.map(dr=>`<tr><td class="sans"><strong>${escapeHtml(dr.driver_name)}</strong></td><td class="num">${dr.days_worked}</td><td class="num">${dr.count}</td><td class="num">$${dr.meter_total.toFixed(2)}</td><td class="num">$${dr.tip_total.toFixed(2)}</td><td class="num">$${dr.grand_total.toFixed(2)}</td><td class="num kpi-red">$${dr.expense_total.toFixed(2)}</td><td class="num">$${dr.owed_driver.toFixed(2)}</td><td class="num kpi-green"><strong>$${dr.driver_earnings.toFixed(2)}</strong></td></tr>`).join('');
  const s=d.summary;
  rows+=`<tr class="total-row"><td class="sans">Fleet Total</td><td class="num">${s.driver_count}</td><td class="num">${s.count}</td><td class="num">$${s.meter_total.toFixed(2)}</td><td class="num">$${s.tip_total.toFixed(2)}</td><td class="num">$${s.grand_total.toFixed(2)}</td><td class="num kpi-red">$${s.expense_total.toFixed(2)}</td><td class="num">$${s.owed_driver.toFixed(2)}</td><td class="num kpi-green">$${s.driver_earnings.toFixed(2)}</td></tr>`;
  out.innerHTML=`<div class="table-scroll"><table class="data-table"><thead><tr><th>Driver</th><th class="num">Days</th><th class="num">Pickups</th><th class="num">Meter</th><th class="num">Tips</th><th class="num">Gross</th><th class="num">Expenses</th><th class="num">Owed</th><th class="num">Earnings</th></tr></thead><tbody class="mono">${rows}</tbody></table></div>`;
  document.getElementById('frPdfBtn').style.display='';
}
function downloadFleetPDF(){
  const p=new URLSearchParams();
  const from=document.getElementById('frFrom').value, to=document.getElementById('frTo').value;
  if(from)p.set('from_date',from); if(to)p.set('to_date',to);
  window.location='/api/admin/fleet-report-pdf?'+p;
}
async function confirmDeleteAll(){
  if(document.getElementById('delConfirmInput').value.trim()!=='DELETE'){ showToast('Type DELETE to confirm'); return; }
  const r=await fetch('/api/admin/delete-all',{method:'POST'});
  if(r.ok){ showToast('Driver database deleted'); setTimeout(()=>window.location.reload(),1200); }
  else{ showToast('Delete failed'); }
}
async function restoreFleetBackup(){
  const inp=document.getElementById('fleetRestoreInput');
  if(!inp.files.length){ showToast('Select a ZIP file first'); return; }
  showToast('Restoring fleet backup…',10000);
  const form=new FormData(); form.append('file',inp.files[0]);
  const r=await fetch('/api/admin/restore/all',{method:'POST',body:form});
  if(r.ok){ const d=await r.json(); showToast('Restored '+d.restored.length+' files'); setTimeout(()=>window.location.reload(),1200); }
  else{ const e=await r.json().catch(()=>({})); showToast(e.detail||'Restore failed'); }
}
async function testAiConn(provider){
  const statusEl = document.getElementById(provider + 'TestStatus');
  const inputEl = document.getElementById(provider + 'ApiKeyInput');
  const enteredKey = inputEl ? inputEl.value.trim() : '';
  statusEl.textContent = 'Testing connection...';
  statusEl.style.color = 'var(--muted)';
  try {
    const res = await fetch('/api/admin/ai/test', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ provider: provider, api_key: enteredKey })
    });
    const data = await res.json();
    if(res.ok && data.ok){
      statusEl.textContent = '✓ ' + (data.message || 'Connected');
      statusEl.style.color = 'var(--cash)';
    } else {
      statusEl.textContent = '✗ ' + (data.error || 'Connection failed');
      statusEl.style.color = 'var(--red)';
    }
  } catch(err){
    statusEl.textContent = '✗ Network error';
    statusEl.style.color = 'var(--red)';
  }
}
</script>
{% endblock %}
"""

# ════════════════════════════════════════════════════════════════
# CSS — Warm Paper & Asphalt Ledger Design System
# ════════════════════════════════════════════════════════════════

CSS = r"""
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
:root{
  --paper:#F6F5F0;
  --surface:#FFFFFF;
  --ink:#161614;
  --asphalt:#1C1C1A;
  --muted:#6B6962;
  --subtle:#9A978E;
  --hairline:#E3E0D7;
  --hairline-d:#CEC9BC;
  --cab:#D49B00;
  --cab-d:#B58300;
  --cab-lt:#FDF8E6;
  --cab-bdr:#F1DF9F;
  --cash:#157A4F;
  --cash-lt:#ECFDF5;
  --credit:#1D5AA6;
  --credit-lt:#EFF6FF;
  --voucher:#6B3FA0;
  --voucher-lt:#F5F3FF;
  --red:#B91C1C;
  --red-lt:#FEF2F2;
  --radius-sm:7px;
  --radius:11px;
  --font-sans:"DM Sans",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  --font-mono:"IBM Plex Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
}
body{
  font-family:var(--font-sans);
  background:var(--paper);
  color:var(--ink);
  font-size:14px;
  line-height:1.5;
  min-height:100vh;
  -webkit-font-smoothing:antialiased;
  padding-bottom:76px;
}
@media(min-width:960px){body{padding-bottom:32px}}
.mono{font-family:var(--font-mono);font-variant-numeric:tabular-nums}
.sans{font-family:var(--font-sans)}
.muted{color:var(--muted)}
.num{text-align:right}
.mt-2{margin-top:8px}.mt-4{margin-top:16px}.mb-4{margin-bottom:16px}
.space-y>*+*{margin-top:18px}

/* Impersonation Banner */
.view-banner{background:var(--asphalt);color:#FDF8E6;font-size:12.5px;padding:8px 16px;display:flex;align-items:center;justify-content:center;gap:12px;position:sticky;top:0;z-index:300}
.view-banner strong{color:var(--cab)}
.view-banner-exit{background:var(--cab);color:var(--ink);border:none;border-radius:6px;padding:4px 10px;font-size:12px;font-weight:700;cursor:pointer}

/* Top Header */
.site-header{position:sticky;top:0;z-index:200;background:rgba(255,255,255,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--hairline)}
.header-inner{max-width:1200px;margin:0 auto;padding:0 16px;height:56px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.header-brand{display:flex;align-items:center;gap:10px;text-decoration:none;color:inherit;min-width:0}
.brand-mark{width:32px;height:32px;border-radius:8px;background:var(--asphalt);color:var(--cab);display:flex;align-items:center;justify-content:center;flex-shrink:0}
.brand-mark svg{width:17px;height:17px}
.brand-copy{min-width:0}
.brand-row{display:flex;align-items:center;gap:6px}
.brand-title{font-weight:700;font-size:15px;letter-spacing:-.02em;color:var(--ink)}
.brand-badge{font-family:var(--font-mono);font-size:10px;font-weight:600;text-transform:uppercase;padding:1px 5px;border-radius:4px;background:var(--paper);border:1px solid var(--hairline);color:var(--muted)}
.brand-sub{font-size:11.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

.desktop-nav{display:none;align-items:center;gap:2px}
@media(min-width:960px){.desktop-nav{display:flex}}
.nav-pill{background:none;border:none;font-family:var(--font-sans);font-size:13.5px;font-weight:500;color:var(--muted);padding:6px 11px;border-radius:7px;text-decoration:none;cursor:pointer;transition:background .12s,color .12s}
.nav-pill:hover{background:var(--paper);color:var(--ink)}
.nav-pill.active{background:var(--paper);color:var(--ink);font-weight:700}

.header-actions{display:flex;align-items:center;gap:8px;flex-shrink:0}
.ico{width:14px;height:14px}

/* Mobile Bottom Bar */
.mobile-bar{position:fixed;bottom:0;left:0;right:0;z-index:200;background:#fff;border-top:1px solid var(--hairline);display:flex;justify-content:space-around;padding:6px 4px calc(6px + env(safe-area-inset-bottom))}
@media(min-width:960px){.mobile-bar{display:none}}
.mob-item{background:none;border:none;font-family:var(--font-sans);color:var(--subtle);text-decoration:none;display:flex;flex-direction:column;align-items:center;gap:2px;font-size:10.5px;font-weight:500;padding:4px 8px;cursor:pointer}
.mob-item svg{width:19px;height:19px}
.mob-item.active{color:var(--ink);font-weight:700}

/* Layout */
.site-main{max-width:1200px;margin:0 auto;padding:18px 16px}
.ledger-wrap{display:flex;flex-direction:column;gap:18px}
.narrow-wrap{max-width:680px;margin:0 auto}
.page-head{display:flex;align-items:baseline;justify-content:space-between}
.page-head h1{font-size:20px;font-weight:700;letter-spacing:-.02em}

.workspace-grid{display:grid;grid-template-columns:1fr;gap:18px;align-items:start}
@media(min-width:960px){.workspace-grid{grid-template-columns:1.85fr 1fr}}
.workspace-main,.workspace-side{display:flex;flex-direction:column;gap:18px}

/* Panels */
.panel{background:var(--surface);border:1px solid var(--hairline);border-radius:var(--radius);overflow:hidden}
.panel-header{padding:12px 16px;border-bottom:1px solid var(--hairline);background:rgba(246,245,240,.55);display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.panel-header-right{display:flex;align-items:center;gap:10px}
.panel-title{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.panel-hint{font-size:11.5px;color:var(--subtle)}
.panel-body{padding:16px}
.danger-panel{border-color:#FECACA}

/* Date Bar & KPIs */
.kpi-panel{padding:16px}
.date-bar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-bottom:14px;border-bottom:1px solid var(--hairline)}
.date-nav{display:flex;align-items:center;gap:6px}
.date-input{width:auto;height:36px;padding:0 10px;background:var(--paper)}
.icon-btn{width:36px;height:36px;border-radius:var(--radius-sm);border:1px solid var(--hairline);background:#fff;color:var(--muted);display:flex;align-items:center;justify-content:center;cursor:pointer}
.icon-btn:hover{background:var(--paper);color:var(--ink)}
.icon-btn svg{width:16px;height:16px}
.date-pills{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.meta-pill{font-size:11.5px;font-weight:600;padding:4px 9px;border-radius:6px;background:var(--paper);border:1px solid var(--hairline);color:var(--ink)}

.kpi-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;padding-top:14px}
@media(min-width:760px){.kpi-grid{grid-template-columns:repeat(4,1fr)}}
.kpi-card{padding:12px 14px;border-radius:9px;background:var(--paper);border:1px solid var(--hairline)}
#kpiOwedCard{transition:background-color .2s ease,border-color .2s ease,color .2s ease}
.kpi-dark{background:var(--asphalt);border-color:var(--asphalt);color:#fff}
.kpi-label{font-size:10.5px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.kpi-dark .kpi-label{color:rgba(255,255,255,.6)}
.kpi-val{font-size:21px;font-weight:700;margin-top:3px;letter-spacing:-.02em}
.kpi-sub{font-size:11px;color:var(--subtle);margin-top:2px}
.kpi-dark .kpi-sub{color:rgba(255,255,255,.48)}
.kpi-green{color:var(--cash)}
.kpi-cab{color:var(--cab)}
.kpi-red{color:var(--red)}

/* Buttons */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:9px 15px;border-radius:var(--radius-sm);font-family:var(--font-sans);font-size:13px;font-weight:600;cursor:pointer;border:1px solid transparent;text-decoration:none;transition:background .12s,border-color .12s,color .12s}
.btn-asphalt{background:var(--asphalt);color:#fff}
.btn-asphalt:hover{background:#000}
.btn-cab{background:var(--cab);color:var(--ink)}
.btn-cab:hover{background:var(--cab-d)}
.btn-ghost{background:#fff;color:var(--ink);border-color:var(--hairline)}
.btn-ghost:hover{background:var(--paper);border-color:var(--hairline-d)}
.btn-danger{background:var(--red);color:#fff}
.btn-danger:hover{background:#991B1B}
.btn-sm{padding:6px 11px;font-size:12px}
.btn-full{width:100%}
.btn-group{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.link-btn{background:none;border:none;padding:0;font-family:var(--font-sans);font-size:11.5px;font-weight:600;color:var(--muted);text-decoration:underline;cursor:pointer}
.link-btn:hover{color:var(--ink)}

/* Forms */
.field-group{display:flex;flex-direction:column;gap:4px;margin-bottom:13px}
.field-label{font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.required{color:var(--cab-d)}
.field-input{width:100%;border:1px solid var(--hairline-d);border-radius:var(--radius-sm);padding:8px 10px;font-size:14px;font-family:var(--font-sans);color:var(--ink);background:#fff;transition:border-color .12s}
.field-input:focus{outline:none;border-color:var(--asphalt)}
.row-2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.divider{border:none;border-top:1px solid var(--hairline);margin:16px 0}
.help-copy{font-size:12.5px;color:var(--muted);margin-bottom:10px}
.formula-box{padding:10px 12px;border-radius:var(--radius-sm);background:var(--paper);border:1px solid var(--hairline);font-size:12px;color:var(--muted)}

/* Quick Entry */
.quick-row{display:flex;flex-direction:column;gap:10px}
.quick-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.status-text{font-size:12px;color:var(--muted)}

/* Dispatch Ledger List */
.ledger-list{display:flex;flex-direction:column}
.empty-msg{padding:36px 20px;text-align:center;color:var(--muted);font-size:13px}
.pickup-row{padding:14px 16px;border-bottom:1px solid var(--hairline);display:flex;justify-content:space-between;align-items:flex-start;gap:12px;transition:background .1s}
.pickup-row:last-child{border-bottom:none}
.pickup-row:hover{background:rgba(246,245,240,.5)}
.pickup-left{min-width:0;flex:1}
.pickup-top{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.time-chip{font-family:var(--font-mono);font-size:11.5px;font-weight:600;color:#8E6600;background:var(--cab-lt);border:1px solid var(--cab-bdr);padding:2px 7px;border-radius:5px}
.pm-badge{font-size:10.5px;font-weight:700;padding:2px 7px;border-radius:5px;border:1px solid transparent;text-transform:uppercase;letter-spacing:.03em}
.pm-cash{background:var(--cash-lt);color:var(--cash);border-color:#A7F3D0}
.pm-credit{background:var(--credit-lt);color:var(--credit);border-color:#BFDBFE}
.pm-voucher{background:var(--voucher-lt);color:var(--voucher);border-color:#DDD6FE}
.pm-none{background:var(--paper);color:var(--muted);border-color:var(--hairline)}
.pickup-cust{font-size:12.5px;font-weight:600;color:var(--ink)}
.pickup-phone{font-size:11.5px;color:var(--subtle)}
.pickup-route{margin-top:6px;font-size:13.5px;color:var(--ink);line-height:1.4}
.pickup-route .arrow{color:var(--subtle);margin:0 4px}
.pickup-route .dest{color:var(--muted)}
.pickup-sub{margin-top:4px;font-size:11.5px;color:var(--subtle)}
.pickup-right{text-align:right;flex-shrink:0}
.pickup-amt{font-size:16px;font-weight:700;color:var(--ink)}
.pickup-actions{margin-top:8px;display:flex;gap:4px;justify-content:flex-end}
.act-btn{background:none;border:1px solid transparent;border-radius:5px;padding:4px 8px;font-size:11.5px;font-weight:600;color:var(--muted);cursor:pointer;font-family:var(--font-sans)}
.act-btn:hover{background:var(--paper);border-color:var(--hairline);color:var(--ink)}
.act-del{color:var(--red)}
.act-del:hover{background:var(--red-lt);border-color:#FECACA}
.act-del.armed{background:var(--red);color:#fff;border-color:var(--red)}

/* Breakdown Table */
.bd-table{width:100%;border-collapse:collapse;font-size:13px}
.bd-table th{font-size:10.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--subtle);padding-bottom:8px;border-bottom:1px solid var(--hairline);text-align:left}
.bd-table td{padding:9px 0;border-bottom:1px solid var(--paper)}
.bd-table tr:last-child td{border-bottom:none}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:7px;vertical-align:middle}
.dot-cash{background:var(--cash)}.dot-credit{background:var(--credit)}.dot-voucher{background:var(--voucher)}

/* Slide-Over Drawer */
.drawer-backdrop{position:fixed;inset:0;background:rgba(22,22,20,.42);z-index:400}
.drawer{position:fixed;top:0;right:0;bottom:0;width:100%;max-width:440px;background:#fff;border-left:1px solid var(--hairline);z-index:410;display:flex;flex-direction:column;transform:translateX(100%);transition:transform .2s ease}
.drawer.open{transform:translateX(0)}
.drawer-header{padding:14px 18px;border-bottom:1px solid var(--hairline);display:flex;align-items:center;justify-content:space-between}
.drawer-header h2{font-size:15px;font-weight:700}
.drawer-body{flex:1;overflow-y:auto;padding:18px}
.calc-total-bar{background:var(--asphalt);color:#fff;border-radius:9px;padding:13px 15px;display:flex;justify-content:space-between;align-items:center;margin:14px 0}
.calc-total-label{font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.07em;color:rgba(255,255,255,.65)}
.calc-total-value{font-size:22px;font-weight:700;color:var(--cab)}

/* Autocomplete */
.autocomplete-wrap{position:relative}
.autocomplete-list{position:absolute;top:100%;left:0;right:0;margin-top:3px;background:#fff;border:1px solid var(--asphalt);border-radius:var(--radius-sm);box-shadow:0 8px 24px rgba(0,0,0,.12);z-index:30;max-height:190px;overflow-y:auto}
.autocomplete-list:empty{display:none}
.ac-item{padding:9px 11px;border-bottom:1px solid var(--hairline);cursor:pointer}
.ac-item:last-child{border-bottom:none}
.ac-item:hover{background:var(--paper)}
.ac-name{font-size:13px;font-weight:600}
.ac-detail{font-size:11px;color:var(--muted)}

/* Modals */
.modal-overlay{position:fixed;inset:0;background:rgba(22,22,20,.48);z-index:500;display:flex;align-items:center;justify-content:center;padding:16px}
.modal-box{background:#fff;border:1px solid var(--hairline);border-radius:var(--radius);width:100%;max-width:520px;max-height:90vh;overflow-y:auto;box-shadow:0 16px 40px rgba(0,0,0,.18)}
.modal-wide{max-width:880px}
.modal-header{padding:14px 18px;border-bottom:1px solid var(--hairline);display:flex;justify-content:space-between;align-items:center;position:sticky;top:0;background:#fff;z-index:2}
.modal-header h2{font-size:15px;font-weight:700}
.modal-close{width:30px;height:30px;border-radius:7px;border:none;background:var(--paper);color:var(--muted);font-size:18px;cursor:pointer;display:flex;align-items:center;justify-content:center}
.modal-close:hover{background:var(--hairline);color:var(--ink)}
.modal-body{padding:18px}

/* Reports & Data Tables */
.table-scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
.data-table{width:100%;border-collapse:collapse;font-size:12.5px;min-width:520px}
.data-table th{padding:9px 12px;text-align:left;font-size:10.5px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);background:var(--paper);border-bottom:1px solid var(--hairline);white-space:nowrap}
.data-table td{padding:9px 12px;border-bottom:1px solid var(--hairline);white-space:nowrap}
.data-table tr:last-child td{border-bottom:none}
.total-row td{background:var(--cab-lt);font-weight:700;border-top:2px solid var(--cab)}
.report-day{border:1px solid var(--hairline);border-radius:var(--radius);overflow:hidden;margin-bottom:14px}
.report-day-hdr{padding:10px 14px;background:var(--paper);border-bottom:1px solid var(--hairline);display:flex;justify-content:space-between;align-items:center;font-size:12.5px;font-weight:700}
.report-shift-bar{padding:5px 14px;background:#fff;border-bottom:1px solid var(--hairline);font-size:11.5px;color:var(--muted)}
.report-expense-row td{background:var(--red-lt);color:var(--red)}
.report-day-foot{padding:9px 14px;background:var(--paper);border-top:1px solid var(--hairline);display:flex;flex-wrap:wrap;gap:12px;font-size:12px}
.report-summary{background:var(--asphalt);color:#fff;border-radius:var(--radius);padding:16px;margin-top:14px}
.report-summary h3{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:var(--cab);margin-bottom:12px}
.summary-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(125px,1fr));gap:10px}
.summary-item{background:rgba(255,255,255,.06);border-radius:7px;padding:10px}
.summary-label{font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:rgba(255,255,255,.5)}
.summary-val{font-size:16px;font-weight:700;margin-top:2px}

/* Backup / Expenses / Shift */
.section-label{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.07em;color:var(--muted);margin:14px 0 8px}
.danger-label{color:var(--red)}
.notice-warn{font-size:12px;color:#854D0E;background:var(--cab-lt);border:1px solid var(--cab-bdr);border-radius:var(--radius-sm);padding:8px 10px;margin-bottom:10px}
.inline-upload{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.inline-upload .field-input{flex:1;min-width:180px}
.restore-row{display:flex;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid var(--hairline)}
.restore-row:last-child{border-bottom:none}
.restore-label{width:76px;font-size:12.5px;font-weight:600;color:var(--muted);flex-shrink:0}
.restore-row input[type=file]{flex:1;font-size:12px}
.inline-confirm{margin-top:10px;padding:10px 12px;border-radius:var(--radius-sm);background:var(--red-lt);border:1px solid #FECACA;font-size:12.5px;color:var(--red)}
.expense-list{display:flex;flex-direction:column;gap:6px}
.expense-item{display:flex;justify-content:space-between;align-items:center;padding:9px 11px;background:var(--paper);border:1px solid var(--hairline);border-radius:var(--radius-sm)}
.expense-item-right{display:flex;align-items:center;gap:8px}
.expense-total-bar{display:flex;justify-content:space-between;align-items:center;padding:10px 12px;background:var(--red-lt);border:1px solid #FECACA;border-radius:var(--radius-sm);margin-top:12px;color:var(--red);font-weight:700}
.shift-stats-bar{display:grid;grid-template-columns:1fr 1fr;gap:10px;background:var(--paper);border:1px solid var(--hairline);border-radius:var(--radius-sm);padding:10px 12px;margin:10px 0}
.shift-stat-label{font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.shift-stat-val{font-size:18px;font-weight:700}
.shift-saved{border:1px solid var(--hairline);border-radius:var(--radius-sm);overflow:hidden}
.shift-saved-row{display:flex;justify-content:space-between;padding:8px 12px;border-bottom:1px solid var(--hairline);font-size:13px}
.shift-saved-row:last-child{border-bottom:none}
.fleet-filter{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end}
.fleet-filter .field-group{margin-bottom:0;min-width:140px;flex:1}

/* Ask & Debrief */
.ask-result{margin-top:14px;padding-top:12px;border-top:1px solid var(--hairline)}
.ask-answer{white-space:pre-wrap;font-size:13.5px;line-height:1.65;max-height:55vh;overflow-y:auto}
.debrief-periods{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-bottom:14px}
.period-btn{padding:8px;border:1px solid var(--hairline);border-radius:var(--radius-sm);background:var(--paper);font-family:var(--font-sans);font-size:12.5px;font-weight:600;color:var(--muted);cursor:pointer}
.period-btn.active{background:var(--asphalt);border-color:var(--asphalt);color:#fff}
.spinner{display:inline-block;width:24px;height:24px;border:2.5px solid var(--hairline);border-top-color:var(--asphalt);border-radius:50%;animation:spin .7s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.debrief-loading-msg{margin-top:8px;font-size:12.5px;color:var(--muted)}
.debrief-md{border-top:1px solid var(--hairline);padding-top:14px;font-size:14px;line-height:1.7}
.debrief-md h3,.debrief-md h4,.debrief-md h5{margin:12px 0 5px}
.debrief-md ul{padding-left:20px;margin:6px 0}
.debrief-md p{margin:8px 0}
.debrief-footer{display:flex;align-items:center;gap:10px;margin-top:14px;padding-top:10px;border-top:1px solid var(--hairline);font-size:11.5px;color:var(--muted);flex-wrap:wrap}
.cached-badge{background:var(--cab-lt);color:#854D0E;border:1px solid var(--cab-bdr);font-size:10px;font-weight:700;padding:2px 7px;border-radius:4px;text-transform:uppercase}

/* Auth Pages */
.auth-body{display:flex;align-items:center;justify-content:center;min-height:100vh;padding:24px;background:var(--paper)}
.auth-card{background:#fff;border:1px solid var(--hairline);border-radius:14px;padding:32px 28px;width:100%;max-width:390px}
.auth-brand{display:flex;align-items:center;gap:8px;margin-bottom:20px}
.auth-title{font-size:21px;font-weight:700;letter-spacing:-.02em}
.auth-sub{font-size:13px;color:var(--muted);margin:3px 0 20px}
.auth-foot{text-align:center;font-size:13px;color:var(--muted);margin-top:18px}
.auth-link{color:var(--ink);font-weight:600}
.inline-msg{padding:10px 12px;border-radius:var(--radius-sm);font-size:13px;font-weight:500;margin-bottom:14px;border:1px solid transparent}
.inline-msg-ok{background:var(--cash-lt);color:var(--cash);border-color:#A7F3D0}
.inline-msg-err{background:var(--red-lt);color:var(--red);border-color:#FECACA}

/* Toast */
.toast{position:fixed;bottom:78px;left:50%;transform:translateX(-50%);background:var(--asphalt);color:#fff;padding:10px 18px;border-radius:8px;font-size:13px;font-weight:500;z-index:9999;box-shadow:0 8px 24px rgba(0,0,0,.2)}
@media(min-width:960px){.toast{bottom:24px}}

/* Custom 2-Tap Analog Clock Picker (Non-Native) */
.clk-input{cursor:pointer;caret-color:transparent}
#clk-overlay{position:fixed;inset:0;background:rgba(22,22,20,.52);z-index:9000;display:flex;align-items:center;justify-content:center}
#clk-popup{background:#fff;border:1px solid var(--hairline);border-radius:16px;padding:20px 18px 16px;width:254px;box-shadow:0 20px 44px rgba(0,0,0,.22)}
#clk-display{font-family:var(--font-mono);font-size:28px;font-weight:700;text-align:center;color:var(--ink);letter-spacing:-.03em;margin-bottom:12px}
#clk-ampm{display:flex;gap:8px;margin-bottom:14px}
#clk-ampm button{flex:1;padding:7px;border:1px solid var(--hairline-d);border-radius:7px;font-family:var(--font-mono);font-size:12.5px;font-weight:700;cursor:pointer;background:#fff;color:var(--muted)}
#clk-ampm button.clk-active{background:var(--asphalt);border-color:var(--asphalt);color:var(--cab)}
#clk-face{position:relative;width:200px;height:200px;border-radius:50%;background:var(--paper);border:1px solid var(--hairline);margin:0 auto 10px}
.clk-num{position:absolute;width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-family:var(--font-mono);font-size:12.5px;font-weight:600;cursor:pointer;color:var(--ink);user-select:none;transition:background .1s,color .1s}
.clk-num:hover{background:var(--cab-lt);color:#8E6600}
.clk-num.clk-sel{background:var(--asphalt);color:var(--cab)}
#clk-hint{text-align:center;font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.08em;font-weight:600;margin-bottom:12px}
#clk-cancel{width:100%;padding:8px;border:1px solid var(--hairline);border-radius:7px;background:#fff;cursor:pointer;font-family:var(--font-sans);font-size:13px;font-weight:600;color:var(--muted)}
#clk-cancel:hover{background:var(--paper);color:var(--ink)}

/* VM Wakeup / Slow-Load Waiting Overlay */
#tl-wake-overlay{position:fixed;inset:0;z-index:9998;background:rgba(22,22,20,.62);backdrop-filter:blur(4px);display:none;align-items:center;justify-content:center;padding:20px}
#tl-wake-overlay.show{display:flex}
.tl-wake-card{background:var(--surface);border:1px solid var(--hairline);border-radius:14px;padding:24px 22px 20px;width:100%;max-width:380px;text-align:center;box-shadow:0 20px 50px rgba(0,0,0,.28)}
.tl-wake-media{width:100%;aspect-ratio:16/9;border-radius:10px;overflow:hidden;background:var(--asphalt);margin-bottom:14px;border:1px solid var(--hairline)}
.tl-wake-media img{width:100%;height:100%;object-fit:cover;display:block}
.tl-wake-title{font-size:16px;font-weight:700;letter-spacing:-.01em;color:var(--ink)}
.tl-wake-sub{font-size:12.5px;color:var(--muted);margin-top:4px}
.tl-wake-bar{height:4px;background:var(--paper);border-radius:99px;overflow:hidden;margin-top:14px;border:1px solid var(--hairline)}
.tl-wake-bar-fill{width:38%;height:100%;background:var(--cab);border-radius:99px;animation:tlWakeSlide 1.3s ease-in-out infinite}
@keyframes tlWakeSlide{0%{transform:translateX(-110%)}100%{transform:translateX(360%)}}
"""

# ════════════════════════════════════════════════════════════════
# JAVASCRIPT — Client Logic + Original Non-Native Clock Picker
# ════════════════════════════════════════════════════════════════

JS = r"""/* TaxiLog v2 client */
function getCsrfToken(){
  const m = document.cookie.match(/(?:^|;\s*)txl_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : '';
}

(function(){
  const _f = window.fetch;
  window.fetch = async function(input, init){
    const opts = init ? Object.assign({}, init) : {};
    const method = String(opts.method || (input && input.method) || 'GET').toUpperCase();
    if(method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS'){
      try {
        const rawUrl = typeof input === 'string' ? input : (input && input.url ? input.url : '');
        const u = new URL(rawUrl, window.location.origin);
        if(u.origin === window.location.origin){
          const tok = getCsrfToken();
          if(tok){
            const hdrs = new Headers(opts.headers || (input && input.headers) || undefined);
            if(!hdrs.has('X-CSRF-Token')) hdrs.set('X-CSRF-Token', tok);
            opts.headers = hdrs;
          }
        }
      } catch(e){}
    }
    const r = await _f(input, opts);
    if(r.status === 401){ window.location.href = '/login'; return r; }
    return r;
  };
})();

function fmt(v){
  const n = parseFloat(v) || 0;
  return (n < 0 ? '-$' : '$') + Math.abs(n).toFixed(2);
}

function localTodayISO(){
  const n = new Date(), p = v => String(v).padStart(2,'0');
  return n.getFullYear() + '-' + p(n.getMonth()+1) + '-' + p(n.getDate());
}

function escapeHtml(s){
  return String(s ?? '')
    .replace(/&/g,'&amp;')
    .replace(/</g,'&lt;')
    .replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;')
    .replace(/'/g,'&#39;');
}

/* ── 12h <-> 24h conversion ──────────────────────────────────── */
function to24h(t){
  if(!t) return '';
  const m = t.match(/^(\d{1,2}):(\d{2})\s*(AM|PM)$/i);
  if(!m) return t;
  let h = parseInt(m[1], 10);
  const min = m[2], p = m[3].toUpperCase();
  if(p === 'PM' && h !== 12) h += 12;
  if(p === 'AM' && h === 12) h = 0;
  return String(h).padStart(2,'0') + ':' + min;
}

function to12h(t){
  if(!t) return '';
  const parts = t.split(':');
  if(parts.length < 2) return t;
  let h = parseInt(parts[0], 10);
  const min = parts[1].slice(0,2);
  const p = h >= 12 ? 'PM' : 'AM';
  if(h > 12) h -= 12;
  if(h === 0) h = 12;
  return String(h).padStart(2,'0') + ':' + min + ' ' + p;
}

/* ── Original Non-Native 2-Tap Analog Clock Picker ───────────── */
(function(){
  const HOURS = [12,1,2,3,4,5,6,7,8,9,10,11];
  const MINS  = [0,5,10,15,20,25,30,35,40,45,50,55];
  let _inp = null, _mode = 'hour', _h = 12, _m = 0, _per = 'AM';

  const ov = document.createElement('div');
  ov.id = 'clk-overlay';
  ov.style.display = 'none';
  ov.innerHTML = '<div id="clk-popup">'
    + '<div id="clk-display">12:00 AM</div>'
    + '<div id="clk-ampm"><button type="button" id="clk-am" class="clk-active">AM</button><button type="button" id="clk-pm">PM</button></div>'
    + '<div id="clk-face"></div>'
    + '<div id="clk-hint">Select hour</div>'
    + '<button type="button" id="clk-cancel">Cancel</button>'
    + '</div>';
  document.body.appendChild(ov);

  function buildFace(items){
    const face = ov.querySelector('#clk-face');
    face.innerHTML = '';
    const R = 76;
    items.forEach((val, i) => {
      const ang = (i * 30 - 90) * Math.PI / 180;
      const x = 100 + R * Math.cos(ang) - 17;
      const y = 100 + R * Math.sin(ang) - 17;
      const el = document.createElement('div');
      const isSel = _mode === 'hour' ? val === _h : val === _m;
      el.className = 'clk-num' + (isSel ? ' clk-sel' : '');
      el.style.left = x + 'px';
      el.style.top  = y + 'px';
      el.textContent = _mode === 'minute' ? String(val).padStart(2,'0') : String(val);
      el.onclick = () => pick(val);
      face.appendChild(el);
    });
  }

  function updDisp(){
    ov.querySelector('#clk-display').textContent =
      String(_h).padStart(2,'0') + ':' + String(_m).padStart(2,'0') + ' ' + _per;
    ov.querySelector('#clk-am').className = _per === 'AM' ? 'clk-active' : '';
    ov.querySelector('#clk-pm').className = _per === 'PM' ? 'clk-active' : '';
  }

  function pick(val){
    if(_mode === 'hour'){
      _h = val;
      _mode = 'minute';
      ov.querySelector('#clk-hint').textContent = 'Select minute';
      buildFace(MINS);
    } else {
      _m = val;
      commit();
    }
    updDisp();
  }

  function commit(){
    if(_inp){
      _inp.value = String(_h).padStart(2,'0') + ':' + String(_m).padStart(2,'0') + ' ' + _per;
      _inp.dispatchEvent(new Event('input', {bubbles:true}));
      _inp.dispatchEvent(new Event('change', {bubbles:true}));
    }
    close();
  }

  function close(){ ov.style.display = 'none'; _inp = null; }

  window.openClockPicker = function(input){
    _inp = input;
    _mode = 'hour';
    const v = input.value;
    const mt = v.match(/^(\d{1,2}):(\d{2})\s*(AM|PM)$/i);
    if(mt){
      _h = parseInt(mt[1], 10);
      _m = Math.round(parseInt(mt[2], 10) / 5) * 5 % 60;
      _per = mt[3].toUpperCase();
    } else {
      _h = 12; _m = 0; _per = 'AM';
    }
    ov.querySelector('#clk-hint').textContent = 'Select hour';
    buildFace(HOURS);
    updDisp();
    ov.style.display = 'flex';
  };

  ov.querySelector('#clk-am').onclick = () => { _per = 'AM'; updDisp(); };
  ov.querySelector('#clk-pm').onclick = () => { _per = 'PM'; updDisp(); };
  ov.querySelector('#clk-cancel').onclick = close;
  ov.addEventListener('click', e => { if(e.target === ov) close(); });
})();

/* ── Toast & Modals ──────────────────────────────────────────── */
function showToast(msg, d=2500){
  const t = document.getElementById('toast');
  if(!t) return;
  t.textContent = msg;
  t.style.display = 'block';
  clearTimeout(t._t);
  t._t = setTimeout(() => t.style.display = 'none', d);
}
function openModal(id){ const el=document.getElementById(id); if(el) el.style.display='flex'; }
function closeModal(id){ const el=document.getElementById(id); if(el) el.style.display='none'; }
document.querySelectorAll('.modal-overlay').forEach(el => {
  el.addEventListener('click', e => { if(e.target === el) el.style.display = 'none'; });
});

/* ── Date Navigation ─────────────────────────────────────────── */
function shiftLogDate(delta){
  const inp = document.getElementById('logDate');
  if(!inp || !inp.value) return;
  const d = new Date(inp.value + 'T12:00:00');
  d.setDate(d.getDate() + delta);
  const p = v => String(v).padStart(2,'0');
  inp.value = d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate());
  loadDailyLog();
}
function setLogToday(){
  const inp = document.getElementById('logDate');
  if(inp){ inp.value = localTodayISO(); loadDailyLog(); }
}
function setDefaultPickupTime(){
  const d = new Date(); d.setMinutes(d.getMinutes() + 20);
  const h24 = String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0');
  const el = document.getElementById('pickup_time');
  if(el) el.value = to12h(h24);
}
function setValue(id, val){ const el = document.getElementById(id); if(el) el.value = val ?? ''; }

/* ── Pickup Drawer (Add / Edit) ──────────────────────────────── */
function openPickupDrawer(editRec = null){
  const form = document.getElementById('pickupForm');
  if(!form) return;
  resetForm();
  if(editRec){
    document.getElementById('drawerTitle').textContent = 'Edit Pickup';
    document.getElementById('submitPickupBtn').textContent = 'Save Changes';
    setValue('edit_pickup_id', editRec.id);
    setValue('pickup_date', editRec.pickup_date);
    setValue('pickup_time', to12h(editRec.pickup_time));
    setValue('street_address', editRec.street_address);
    setValue('city', editRec.city);
    setValue('customer_name', editRec.customer_name);
    setValue('phone_number', editRec.phone_number);
    setValue('destination_address', editRec.destination_address);
    setValue('meter_total', editRec.meter_total || '');
    setValue('payment_method', editRec.payment_method);
    setValue('tip', editRec.tip || '');
    setValue('tip_payment_method', editRec.tip_payment_method);
    setValue('tip2', editRec.tip2 || '');
    setValue('tip2_payment_method', editRec.tip2_payment_method);
    document.getElementById('tip2Wrap').style.display = (editRec.tip2 > 0) ? 'grid' : 'none';
  } else {
    document.getElementById('drawerTitle').textContent = 'New Pickup';
    document.getElementById('submitPickupBtn').textContent = 'Record Pickup';
    setValue('edit_pickup_id', '');
    const ld = document.getElementById('logDate');
    if(ld && ld.value) setValue('pickup_date', ld.value);
    setDefaultPickupTime();
  }
  updateCalcTotal();
  document.getElementById('drawerBackdrop').style.display = 'block';
  const dr = document.getElementById('pickupDrawer');
  dr.setAttribute('aria-hidden', 'false');
  requestAnimationFrame(() => dr.classList.add('open'));
}

function closePickupDrawer(){
  const dr = document.getElementById('pickupDrawer');
  if(!dr) return;
  dr.classList.remove('open');
  dr.setAttribute('aria-hidden', 'true');
  setTimeout(() => { document.getElementById('drawerBackdrop').style.display = 'none'; }, 180);
}

function toggleSecondTip(){
  const w = document.getElementById('tip2Wrap');
  if(w) w.style.display = (w.style.display === 'none' || !w.style.display) ? 'grid' : 'none';
}

function updateCalcTotal(){
  const m  = parseFloat(document.getElementById('meter_total')?.value) || 0;
  const t  = parseFloat(document.getElementById('tip')?.value) || 0;
  const t2 = parseFloat(document.getElementById('tip2')?.value) || 0;
  const el = document.getElementById('calcTotal');
  if(el) el.textContent = fmt(m + t + t2);
}

function autoTipPm(){
  const tip = parseFloat(document.getElementById('tip')?.value) || 0;
  const tpm = document.getElementById('tip_payment_method');
  const pm  = document.getElementById('payment_method')?.value;
  if(tip > 0 && tpm && !tpm.value && pm) tpm.value = pm;
}

function resetForm(){
  ['edit_pickup_id','street_address','city','customer_name','phone_number',
   'destination_address','meter_total','tip','tip2','payment_method',
   'tip_payment_method','tip2_payment_method'].forEach(id => setValue(id, ''));
  const w = document.getElementById('tip2Wrap');
  if(w) w.style.display = 'none';
  setDefaultPickupTime();
  updateCalcTotal();
  clearAC();
}

/* ── Customer Autocomplete ───────────────────────────────────── */
let acTimer = null;
function suggestCustomers(input, field){
  clearTimeout(acTimer);
  const q = input.value.trim();
  const listId = field === 'phone' ? 'ac-phone' : field === 'address' ? 'ac-address' : 'ac-name';
  if(q.length < 2){ clearAC(); return; }
  acTimer = setTimeout(async () => {
    const r = await fetch('/api/customers/suggest?q=' + encodeURIComponent(q));
    renderAC(listId, await r.json());
  }, 180);
}
function renderAC(listId, customers){
  clearAC();
  const list = document.getElementById(listId);
  if(!list || !customers.length) return;
  customers.forEach(c => {
    const d = document.createElement('div');
    d.className = 'ac-item';
    d.innerHTML = '<div class="ac-name">' + escapeHtml(c.name || '—') + '</div>'
      + '<div class="ac-detail">' + escapeHtml(c.street_address || '')
      + (c.city ? ', ' + escapeHtml(c.city) : '')
      + (c.phone ? ' · ' + escapeHtml(c.phone) : '') + '</div>';
    d.onclick = () => { fillFromCustomer(c); clearAC(); };
    list.appendChild(d);
  });
}
function clearAC(){
  ['ac-phone','ac-address','ac-name'].forEach(id => {
    const el = document.getElementById(id); if(el) el.innerHTML = '';
  });
}
function fillFromCustomer(c){
  if(c.name) setValue('customer_name', c.name);
  if(c.street_address) setValue('street_address', c.street_address);
  if(c.city) setValue('city', c.city);
  if(c.phone) setValue('phone_number', c.phone);
}
async function lookupByPhone(){
  const phone = document.getElementById('phone_number')?.value.trim();
  if(!phone) return;
  const c = await (await fetch('/api/customers/lookup?phone=' + encodeURIComponent(phone))).json();
  if(c && c.name) fillFromCustomer(c);
}
document.addEventListener('click', e => { if(!e.target.closest('.autocomplete-wrap')) clearAC(); });

/* ── Quick Entry ─────────────────────────────────────────────── */
async function parseQuickEntry(){
  const status = document.getElementById('quickStatus');
  const text = document.getElementById('quickText').value.trim();
  if(!text){ status.textContent = 'Type or dictate the call first.'; return; }
  const n = new Date(), p = v => String(v).padStart(2,'0');
  status.textContent = 'Reading…';
  let d;
  try{
    const r = await fetch('/api/parse-pickup', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        text,
        local_date: n.getFullYear() + '-' + p(n.getMonth()+1) + '-' + p(n.getDate()),
        local_time: p(n.getHours()) + ':' + p(n.getMinutes())
      })
    });
    d = await r.json();
  } catch(err){ status.textContent = 'Network error.'; return; }
  if(!d || d.error){ status.textContent = (d && d.error) || 'No response.'; return; }
  openPickupDrawer();
  const f = d.fields || {};
  Object.keys(f).forEach(k => {
    if(!f[k]) return;
    setValue(k, k === 'pickup_time' ? to12h(f[k]) : f[k]);
  });
  if(parseFloat(f.tip2) > 0) document.getElementById('tip2Wrap').style.display = 'grid';
  updateCalcTotal();
  status.textContent = '';
  showToast('Review fields, then Record Pickup');
}
function clearQuickEntry(){
  const t = document.getElementById('quickText'); if(t) t.value = '';
  const s = document.getElementById('quickStatus'); if(s) s.textContent = '';
}

/* ── Submit Pickup (Create or Update) ────────────────────────── */
async function submitPickup(e){
  e.preventDefault();
  const f = e.target;
  const editId = document.getElementById('edit_pickup_id').value;
  if(!f.pickup_time.value.trim()){ showToast('Select a pickup time'); return; }
  const meter = parseFloat(f.meter_total.value) || 0;
  const tip   = parseFloat(f.tip.value) || 0;
  const tip2  = parseFloat(f.tip2.value) || 0;
  if(meter > 0 && !f.payment_method.value){ showToast('Select a Payment method'); return; }
  if(tip > 0 && !f.tip_payment_method.value){
    if(f.payment_method.value) f.tip_payment_method.value = f.payment_method.value;
    else { showToast('Select a Tip Payment method'); return; }
  }
  if(tip2 > 0 && !f.tip2_payment_method.value){ showToast('Select a payment method for 2nd Tip'); return; }

  const data = {
    pickup_date: f.pickup_date.value,
    pickup_time: to24h(f.pickup_time.value),
    street_address: f.street_address.value,
    city: f.city.value,
    customer_name: f.customer_name.value,
    phone_number: f.phone_number.value,
    destination_address: f.destination_address.value,
    meter_total: f.meter_total.value,
    payment_method: f.payment_method.value,
    tip: f.tip.value,
    tip_payment_method: f.tip_payment_method.value,
    tip2: f.tip2.value,
    tip2_payment_method: f.tip2_payment_method.value,
  };
  const url = editId ? '/api/pickups/' + editId : '/api/pickups';
  const method = editId ? 'PUT' : 'POST';
  const r = await fetch(url, { method, headers: {'Content-Type':'application/json'}, body: JSON.stringify(data) });
  if(r.ok){
    showToast(editId ? 'Pickup updated' : 'Pickup recorded');
    closePickupDrawer();
    const ld = document.getElementById('logDate');
    if(ld && data.pickup_date) ld.value = data.pickup_date;
    loadDailyLog();
  } else {
    const err = await r.json().catch(() => ({}));
    showToast(err.detail || 'Error saving pickup');
  }
}

/* ── Daily Log & Totals ──────────────────────────────────────── */
async function loadDailyLog(){
  const el = document.getElementById('logDate');
  if(!el) return;
  const d = el.value;
  const [pickups, totals, shifts] = await Promise.all([
    fetch('/api/pickups?date=' + d).then(r => r.json()),
    fetch('/api/daily-totals?date=' + d).then(r => r.json()),
    fetch('/api/shifts?date=' + d).then(r => r.json()),
  ]);
  renderLog(pickups);
  renderTotals(totals);
  const sp = document.getElementById('shiftPill');
  if(sp){
    if(shifts.length && (shifts[0].start_time || shifts[0].miles > 0)){
      const s = shifts[0];
      sp.textContent = (s.start_time ? to12h(s.start_time) : '') + (s.end_time ? '–' + to12h(s.end_time) : '')
        + (s.miles > 0 ? ' · ' + Math.round(s.miles) + ' mi' : '');
      sp.style.display = 'inline-block';
    } else {
      sp.style.display = 'none';
    }
  }
}

function pmBadge(pm){
  if(!pm) return '';
  const cls = {cash:'pm-cash', credit:'pm-credit', voucher:'pm-voucher'}[pm.toLowerCase()] || 'pm-none';
  return '<span class="pm-badge ' + cls + '">' + escapeHtml(pm) + '</span>';
}

function renderLog(pickups){
  const list = document.getElementById('logList');
  const badge = document.getElementById('logCountBadge');
  if(badge) badge.textContent = pickups.length + (pickups.length === 1 ? ' entry' : ' entries');
  if(!list) return;
  if(!pickups.length){
    list.innerHTML = '<p class="empty-msg">No pickups recorded for this date.</p>';
    return;
  }
  const ro = (typeof IS_READONLY !== 'undefined' && IS_READONLY);
  list.innerHTML = pickups.map(p => {
    const tipParts = [];
    if(p.meter_total > 0) tipParts.push('Meter ' + fmt(p.meter_total));
    if(p.tip > 0) tipParts.push('Tip ' + fmt(p.tip) + (p.tip_payment_method ? ' ' + p.tip_payment_method : ''));
    if(p.tip2 > 0) tipParts.push('2nd Tip ' + fmt(p.tip2) + (p.tip2_payment_method ? ' ' + p.tip2_payment_method : ''));
    return '<div class="pickup-row">'
      + '<div class="pickup-left">'
        + '<div class="pickup-top">'
          + '<span class="time-chip">' + escapeHtml(to12h(p.pickup_time) || '--:--') + '</span>'
          + pmBadge(p.payment_method)
          + (p.customer_name ? '<span class="pickup-cust">' + escapeHtml(p.customer_name) + '</span>' : '')
          + (p.phone_number ? '<span class="pickup-phone mono">' + escapeHtml(p.phone_number) + '</span>' : '')
        + '</div>'
        + '<div class="pickup-route">'
          + '<strong>' + escapeHtml(p.street_address) + (p.city ? ', ' + escapeHtml(p.city) : '') + '</strong>'
          + '<span class="arrow">&rarr;</span>'
          + '<span class="dest">' + escapeHtml(p.destination_address || '—') + '</span>'
        + '</div>'
        + (tipParts.length ? '<div class="pickup-sub mono">' + escapeHtml(tipParts.join(' · ')) + '</div>' : '')
      + '</div>'
      + '<div class="pickup-right">'
        + '<div class="pickup-amt mono">' + fmt(p.calculated_total) + '</div>'
        + '<div class="pickup-actions">'
          + (ro ? '' : '<button type="button" class="act-btn" data-action="edit" data-id="' + escapeHtml(p.id) + '">Edit</button>')
          + (p.destination_address ? '<button type="button" class="act-btn" data-action="map" data-id="' + escapeHtml(p.id) + '">Map</button>' : '')
          + (ro ? '' : '<button type="button" class="act-btn act-del" data-action="delete" data-id="' + escapeHtml(p.id) + '">Del</button>')
        + '</div>'
      + '</div>'
    + '</div>';
  }).join('');
}

function renderTotals(t){
  if(!t) return;
  const set = (id, val) => { const e = document.getElementById(id); if(e) e.textContent = val; };
  if(t.pay_mode){
    const modeNames = {standard:'Standard', gate:'Gate', commission:'Commission', owner:'Owner', mixed:'Mixed'};
    set('payModePill', modeNames[t.pay_mode] || t.pay_mode);
  }
  set('kpiEarnings', fmt(t.driver_earnings !== undefined ? t.driver_earnings : t.owed_driver));
  set('kpiOwed', fmt(t.owed_driver));
  styleOwedCard(t.owed_driver);
  set('kpiGross', fmt(t.grand_total));
  set('kpiCount', (t.count || 0) + (t.count === 1 ? ' pickup' : ' pickups'));
  set('kpiExpenses', fmt(t.expense_total || 0));
  set('bdMeterCash', fmt(t.meter_cash));
  set('bdTipCash', fmt(t.tip_cash));
  set('bdMeterCredit', fmt(t.meter_credit));
  set('bdTipCredit', fmt(t.tip_credit));
  set('bdMeterVoucher', fmt(t.meter_voucher));
  set('bdTipVoucher', fmt(t.tip_voucher));
}

/* ── Dynamic Green/Red Intensity for Owed Driver Card ────────── */
function styleOwedCard(val){
  const card  = document.getElementById('kpiOwedCard');
  const valEl = document.getElementById('kpiOwed');
  const lblEl = document.getElementById('kpiOwedLabel');
  const subEl = document.getElementById('kpiOwedSub');
  if(!card || !valEl) return;
  const n = parseFloat(val) || 0;
  if(Math.abs(n) < 0.005){
    card.style.backgroundColor = '';
    card.style.borderColor = '';
    valEl.style.color = '';
    if(lblEl) lblEl.style.color = '';
    if(subEl){ subEl.style.color = ''; subEl.textContent = 'Company settlement'; }
    return;
  }
  const t = Math.min(Math.abs(n) / 100, 1);
  if(n > 0){
    const l = Math.round(93 - t * 69); // 93% (light green) -> 24% (dark green at $100+)
    const s = Math.round(52 + t * 20);
    card.style.backgroundColor = `hsl(152, ${s}%, ${l}%)`;
    card.style.borderColor = `hsl(152, ${s}%, ${Math.max(l - 10, 14)}%)`;
    const darkBg = l <= 56;
    valEl.style.color = darkBg ? '#FFFFFF' : '#0E5235';
    if(lblEl) lblEl.style.color = darkBg ? 'rgba(255,255,255,0.78)' : 'rgba(14,82,53,0.75)';
    if(subEl){
      subEl.style.color = darkBg ? 'rgba(255,255,255,0.68)' : 'rgba(14,82,53,0.65)';
      subEl.textContent = 'Company owes you';
    }
  } else {
    const l = Math.round(94 - t * 66); // 94% (light red) -> 28% (dark red at -$100+)
    const s = Math.round(74 + t * 4);
    card.style.backgroundColor = `hsl(2, ${s}%, ${l}%)`;
    card.style.borderColor = `hsl(2, ${s}%, ${Math.max(l - 10, 16)}%)`;
    const darkBg = l <= 56;
    valEl.style.color = darkBg ? '#FFFFFF' : '#881313';
    if(lblEl) lblEl.style.color = darkBg ? 'rgba(255,255,255,0.78)' : 'rgba(136,19,19,0.75)';
    if(subEl){
      subEl.style.color = darkBg ? 'rgba(255,255,255,0.68)' : 'rgba(136,19,19,0.65)';
      subEl.textContent = 'You owe company';
    }
  }
}

/* ── Pickup Row Actions (Edit, Map, 2-Tap Delete) ────────────── */
document.addEventListener('click', async e => {
  const btn = e.target.closest('.act-btn[data-action]');
  if(!btn) return;
  const action = btn.dataset.action;
  const id = btn.dataset.id;
  if(action === 'edit'){
    const r = await fetch('/api/pickups/' + encodeURIComponent(id));
    if(r.ok) openPickupDrawer(await r.json());
    else showToast('Could not load pickup');
  } else if(action === 'map'){
    const r = await fetch('/api/pickups/' + encodeURIComponent(id));
    if(!r.ok){ showToast('Could not load pickup'); return; }
    const p = await r.json();
    const orig = encodeURIComponent((p.street_address || '') + (p.city ? ', ' + p.city : ''));
    const dest = encodeURIComponent(p.destination_address || '');
    const extUrl = 'https://www.google.com/maps/dir/?api=1&origin=' + orig + '&destination=' + dest;
    const body = document.getElementById('mapModalBody');
    let html = '<p class="help-copy"><strong>From:</strong> ' + escapeHtml(p.street_address + (p.city ? ', ' + p.city : ''))
      + '<br><strong>To:</strong> ' + escapeHtml(p.destination_address || '—') + '</p>';
    if(typeof GMAPS_KEY !== 'undefined' && GMAPS_KEY){
      html += '<iframe style="width:100%;height:380px;border:0;border-radius:8px" loading="lazy" allowfullscreen src="https://www.google.com/maps/embed/v1/directions?key='
        + encodeURIComponent(GMAPS_KEY) + '&origin=' + orig + '&destination=' + dest + '"></iframe>';
    }
    html += '<div class="btn-group mt-4"><a href="' + extUrl + '" target="_blank" rel="noopener" class="btn btn-asphalt btn-sm">Open in Google Maps</a></div>';
    body.innerHTML = html;
    openModal('mapModal');
  } else if(action === 'delete'){
    if(btn.classList.contains('armed')){
      const r = await fetch('/api/pickups/' + encodeURIComponent(id), {method:'DELETE'});
      if(r.ok){ showToast('Pickup deleted'); loadDailyLog(); }
      else showToast('Error deleting pickup');
    } else {
      btn.classList.add('armed');
      btn.textContent = 'Confirm?';
      setTimeout(() => { if(btn.isConnected){ btn.classList.remove('armed'); btn.textContent = 'Del'; } }, 3500);
    }
  } else if(action === 'delete-expense'){
    await deleteExpense(id);
  }
});

/* ── Expenses Modal ──────────────────────────────────────────── */
function openExpenseModal(){
  const ld = document.getElementById('logDate');
  const d = (ld && ld.value) ? ld.value : localTodayISO();
  setValue('exp_date', d);
  openModal('expenseModal');
  loadExpenses();
}
async function loadExpenses(){
  const d = document.getElementById('exp_date')?.value;
  if(!d) return;
  const exps = await (await fetch('/api/expenses?date=' + d)).json();
  const list = document.getElementById('expenseList');
  const bar = document.getElementById('expenseTotalBar');
  const val = document.getElementById('expenseTotalVal');
  if(!exps.length){
    list.innerHTML = '<p class="empty-msg" style="padding:18px 0">No expenses for this date.</p>';
    bar.style.display = 'none';
    return;
  }
  const ro = (typeof IS_READONLY !== 'undefined' && IS_READONLY);
  list.innerHTML = exps.map(x =>
    '<div class="expense-item">'
      + '<div><strong>' + escapeHtml(x.category) + '</strong>'
      + (x.notes ? '<div class="muted" style="font-size:12px">' + escapeHtml(x.notes) + '</div>' : '') + '</div>'
      + '<div class="expense-item-right">'
        + '<span class="mono kpi-red" style="font-weight:700">' + fmt(x.amount) + '</span>'
        + (ro ? '' : '<button type="button" class="act-btn act-del" data-action="delete-expense" data-id="' + escapeHtml(x.id) + '">Del</button>')
      + '</div>'
    + '</div>'
  ).join('');
  const tot = exps.reduce((s, x) => s + (parseFloat(x.amount) || 0), 0);
  val.textContent = fmt(tot);
  bar.style.display = 'flex';
}
async function submitExpense(e){
  e.preventDefault();
  const data = {
    date: document.getElementById('exp_date').value,
    category: document.getElementById('exp_category').value,
    amount: document.getElementById('exp_amount').value,
    notes: document.getElementById('exp_notes').value,
  };
  const r = await fetch('/api/expenses', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
  if(r.ok){
    setValue('exp_amount', ''); setValue('exp_notes', '');
    showToast('Expense added');
    loadExpenses(); loadDailyLog();
  } else showToast('Error adding expense');
}
async function deleteExpense(id){
  const r = await fetch('/api/expenses/' + encodeURIComponent(id), {method:'DELETE'});
  if(r.ok){ showToast('Expense deleted'); loadExpenses(); loadDailyLog(); }
  else showToast('Error deleting expense');
}

/* ── Shift Modal ─────────────────────────────────────────────── */
function openShiftModal(){
  const ld = document.getElementById('logDate');
  const d = (ld && ld.value) ? ld.value : localTodayISO();
  setValue('sh_date', d);
  openModal('shiftModal');
  loadShift();
}
async function loadShift(){
  const d = document.getElementById('sh_date')?.value;
  if(!d) return;
  const shifts = await (await fetch('/api/shifts?date=' + d)).json();
  const s = shifts[0];
  setValue('sh_start', s && s.start_time ? to12h(s.start_time) : '');
  setValue('sh_end', s && s.end_time ? to12h(s.end_time) : '');
  setValue('sh_odo_start', s && s.odometer_start ? s.odometer_start : '');
  setValue('sh_odo_end', s && s.odometer_end ? s.odometer_end : '');
  setValue('sh_notes', s && s.notes ? s.notes : '');
  calcShiftStats();
  if(s) renderShiftSaved(s);
  else { const el = document.getElementById('shiftSaved'); if(el) el.style.display = 'none'; }
}

function calcShiftStats(){
  const bar = document.getElementById('shiftStatsBar');
  if(!bar) return;
  const milesEl = document.getElementById('shiftMilesVal');
  const hrsEl = document.getElementById('shiftHoursVal');
  if(milesEl) milesEl.textContent = '0';
  if(hrsEl) hrsEl.textContent = '0.0';
  const s = to24h(document.getElementById('sh_start')?.value);
  const e = to24h(document.getElementById('sh_end')?.value);
  const os = parseFloat(document.getElementById('sh_odo_start')?.value) || 0;
  const oe = parseFloat(document.getElementById('sh_odo_end')?.value) || 0;
  let show = false;
  if(oe > os){ if(milesEl) milesEl.textContent = Math.round(oe - os); show = true; }
  if(s && e){
    const sm = parseInt(s.split(':')[0],10)*60 + parseInt(s.split(':')[1],10);
    const em = parseInt(e.split(':')[0],10)*60 + parseInt(e.split(':')[1],10);
    let diff = em - sm; if(diff < 0) diff += 1440;
    if(hrsEl) hrsEl.textContent = (diff / 60).toFixed(1); show = true;
  }
  bar.style.display = show ? 'grid' : 'none';
}
async function submitShift(e){
  e.preventDefault();
  const data = {
    date: document.getElementById('sh_date').value,
    start_time: to24h(document.getElementById('sh_start').value),
    end_time: to24h(document.getElementById('sh_end').value),
    odometer_start: document.getElementById('sh_odo_start').value || 0,
    odometer_end: document.getElementById('sh_odo_end').value || 0,
    notes: document.getElementById('sh_notes').value,
  };
  const r = await fetch('/api/shifts', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
  if(r.ok){ showToast('Shift saved'); renderShiftSaved(await r.json()); loadDailyLog(); }
  else showToast('Error saving shift');
}
function renderShiftSaved(s){
  const el = document.getElementById('shiftSaved');
  if(!el) return;
  let hrs = '—';
  if(s.start_time && s.end_time){
    const sm = parseInt(s.start_time.split(':')[0],10)*60 + parseInt(s.start_time.split(':')[1],10);
    const em = parseInt(s.end_time.split(':')[0],10)*60 + parseInt(s.end_time.split(':')[1],10);
    let d = em - sm; if(d < 0) d += 1440;
    hrs = (d / 60).toFixed(1) + ' hrs';
  }
  el.innerHTML = '<div class="shift-saved-row"><span class="muted">Start</span><strong class="mono">' + escapeHtml(to12h(s.start_time) || '—') + '</strong></div>'
    + '<div class="shift-saved-row"><span class="muted">End</span><strong class="mono">' + escapeHtml(to12h(s.end_time) || '—') + '</strong></div>'
    + '<div class="shift-saved-row"><span class="muted">Hours</span><strong class="mono">' + hrs + '</strong></div>'
    + '<div class="shift-saved-row"><span class="muted">Miles</span><strong class="mono">' + (s.miles > 0 ? Math.round(s.miles) + ' mi' : '—') + '</strong></div>';
  el.style.display = 'block';
}

/* ── Reports Modal ───────────────────────────────────────────── */
function openReportModal(){
  const today = localTodayISO();
  const f = document.getElementById('rptFrom'), t = document.getElementById('rptTo');
  if(f && !f.value) f.value = today.slice(0, 7) + '-01';
  if(t && !t.value) t.value = today;
  openModal('reportModal');
}
async function generateReport(){
  const from = document.getElementById('rptFrom').value;
  const to   = document.getElementById('rptTo').value;
  const p = new URLSearchParams();
  if(from) p.set('from_date', from);
  if(to)   p.set('to_date', to);
  const data = await (await fetch('/api/report?' + p)).json();
  const out = document.getElementById('reportOutput');
  if(!data.days || !data.days.length){ out.innerHTML = '<p class="empty-msg">No data for this date range.</p>'; return; }
  const modeLabels = {standard:'Standard Split', gate:'Flat Gate Fee', commission:'Commission Split', owner:'Owner-Operator', mixed:'Mixed Rates'};
  const showDayMode = data.summary && data.summary.pay_mode === 'mixed';
  const dayBlocks = data.days.map(day => {
    const rows = day.pickups.map(p =>
      '<tr><td class="mono">' + escapeHtml(to12h(p.pickup_time)) + '</td>'
      + '<td>' + escapeHtml(p.street_address + (p.city ? ', ' + p.city : '')) + '</td>'
      + '<td>' + escapeHtml(p.destination_address || '—') + '</td>'
      + '<td>' + escapeHtml(p.customer_name || '—') + '</td>'
      + '<td class="num mono">' + fmt(p.meter_total) + '</td>'
      + '<td>' + escapeHtml(p.payment_method || '—') + '</td>'
      + '<td class="num mono">' + fmt((p.tip || 0) + (p.tip2 || 0)) + '</td>'
      + '<td class="num mono"><strong>' + fmt(p.calculated_total) + '</strong></td></tr>'
    ).join('');
    const expRows = (day.expenses || []).map(e =>
      '<tr class="report-expense-row"><td colspan="4">' + escapeHtml(e.category + (e.notes ? ' – ' + e.notes : '')) + '</td>'
      + '<td colspan="4" class="num mono">-' + fmt(e.amount) + '</td></tr>'
    ).join('');
    let shiftBar = '';
    if(day.shift && (day.shift.start_time || day.shift.end_time || day.shift.miles > 0)){
      const sh = day.shift;
      const parts = [];
      if(sh.start_time || sh.end_time) parts.push((sh.start_time ? to12h(sh.start_time) : '—') + (sh.end_time ? ' – ' + to12h(sh.end_time) : ''));
      if(sh.miles > 0) parts.push(Math.round(sh.miles) + ' mi');
      if(sh.notes) parts.push(sh.notes);
      shiftBar = '<div class="report-shift-bar mono">Shift: ' + escapeHtml(parts.join(' · ')) + '</div>';
    }
    const t = day.totals;
    const tableBlock = (rows || expRows)
      ? '<div class="table-scroll"><table class="data-table"><thead><tr><th>Time</th><th>From</th><th>To</th><th>Customer</th><th class="num">Meter</th><th>Pay</th><th class="num">Tip</th><th class="num">Total</th></tr></thead><tbody>' + rows + expRows + '</tbody></table></div>'
      : '';
    return '<div class="report-day">'
      + '<div class="report-day-hdr"><span class="mono">' + day.date + (showDayMode && t.pay_mode ? ' · ' + escapeHtml(modeLabels[t.pay_mode] || t.pay_mode) : '') + '</span><span class="mono">' + t.count + ' rides · ' + fmt(t.grand_total) + '</span></div>'
      + shiftBar
      + tableBlock
      + '<div class="report-day-foot mono"><span>Cash ' + fmt(t.meter_cash) + '</span><span>Credit ' + fmt(t.meter_credit) + '</span><span>Voucher ' + fmt(t.meter_voucher) + '</span>' + (t.expense_total > 0 ? '<span class="kpi-red">Exp -' + fmt(t.expense_total) + '</span>' : '') + '<strong>Owed ' + fmt(t.owed_driver) + '</strong><strong class="kpi-green">Earnings ' + fmt(t.driver_earnings) + '</strong></div>'
    + '</div>';
  }).join('');
  const s = data.summary;
  const items = [
    ['Pickups', s.count, ''], ['Cash Meter', fmt(s.meter_cash), ''], ['Credit Meter', fmt(s.meter_credit), ''],
    ['Voucher Meter', fmt(s.meter_voucher), ''], ['Cash Tips', fmt(s.tip_cash), ''], ['Credit Tips', fmt(s.tip_credit), ''],
    ['Voucher Tips', fmt(s.tip_voucher), ''], ['Gross', fmt(s.grand_total), ''], ['Expenses', fmt(s.expense_total || 0), ''],
    ['Owed Driver', fmt(s.owed_driver), 'kpi-cab'], ['Earnings', fmt(s.driver_earnings), 'kpi-green']
  ];
  out.innerHTML = '<div class="report-summary"><h3>Summary &mdash; ' + (modeLabels[s.pay_mode] || 'Standard') + '</h3><div class="summary-grid">'
    + items.map(([l,v,c]) => '<div class="summary-item"><div class="summary-label">' + l + '</div><div class="summary-val mono ' + c + '">' + v + '</div></div>').join('')
    + '</div></div><div class="mt-4">' + dayBlocks + '</div>';
}
function downloadReportCSV(){
  const p = new URLSearchParams();
  const f = document.getElementById('rptFrom').value, t = document.getElementById('rptTo').value;
  if(f) p.set('from_date', f); if(t) p.set('to_date', t);
  window.location.href = '/api/report/csv?' + p;
}
function downloadReportPDF(){
  const p = new URLSearchParams();
  const f = document.getElementById('rptFrom').value, t = document.getElementById('rptTo').value;
  if(f) p.set('from_date', f); if(t) p.set('to_date', t);
  window.location.href = '/api/report-pdf?' + p;
}

/* ── Backup & Restore ────────────────────────────────────────── */
async function restoreFromZip(){
  const inp = document.getElementById('restoreZip');
  if(!inp.files.length){ showToast('Select a ZIP file first'); return; }
  const form = new FormData(); form.append('file', inp.files[0]);
  const r = await fetch('/api/restore/all', {method:'POST', body:form});
  if(r.ok){
    const d = await r.json();
    showToast('Restored ' + d.restored.length + ' files');
    closeModal('backupModal');
    setTimeout(() => window.location.reload(), 600);
  } else {
    const err = await r.json().catch(() => ({}));
    showToast(err.detail || 'Restore failed');
  }
}
async function restoreFile(type){
  const inp = document.getElementById('restore' + type.charAt(0).toUpperCase() + type.slice(1));
  if(!inp || !inp.files.length){ showToast('Select a JSON file first'); return; }
  const form = new FormData(); form.append('file', inp.files[0]);
  const r = await fetch('/api/restore/' + type, {method:'POST', body:form});
  if(r.ok){ showToast(type + ' restored'); if(type === 'pickups' || type === 'expenses' || type === 'shifts') loadDailyLog(); if(type === 'profile') window.location.reload(); }
  else { const err = await r.json().catch(() => ({})); showToast(err.detail || 'Restore failed'); }
}
function showInlineDeleteAll(){ document.getElementById('delAllConfirmBox').style.display = 'block'; }
function hideInlineDeleteAll(){ document.getElementById('delAllConfirmBox').style.display = 'none'; }
async function confirmDeleteAllDriver(){
  const r = await fetch('/api/pickups', {method:'DELETE'});
  if(r.ok){ showToast('All pickups & customers erased'); hideInlineDeleteAll(); closeModal('backupModal'); loadDailyLog(); }
  else showToast('Error erasing data');
}

/* ── Ask Panel ───────────────────────────────────────────────── */
(function(){
  const today = new Date(), ago = new Date(today); ago.setDate(ago.getDate() - 30);
  const p = v => String(v).padStart(2,'0');
  const iso = d => d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate());
  const f = document.getElementById('askFrom'), t = document.getElementById('askTo');
  if(f) f.value = iso(ago); if(t) t.value = iso(today);
})();
async function submitAsk(){
  const q = document.getElementById('askQuestion')?.value.trim();
  if(!q) return;
  const res = document.getElementById('askResult'), ans = document.getElementById('askAnswer');
  res.style.display = 'block'; ans.textContent = 'Thinking…';
  const r = await fetch('/api/ask', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({question:q, from_date:document.getElementById('askFrom').value, to_date:document.getElementById('askTo').value})
  });
  const d = await r.json();
  ans.textContent = d.answer || d.error || 'No response.';
}
function clearAsk(){
  setValue('askQuestion', '');
  const res = document.getElementById('askResult'); if(res) res.style.display = 'none';
}

/* ── Debrief Page ────────────────────────────────────────────── */
let debriefPeriod = 'day';
function setPeriod(btn){
  debriefPeriod = btn.dataset.period;
  document.querySelectorAll('.period-btn').forEach(b => b.classList.toggle('active', b === btn));
  const c = document.getElementById('debriefCustom');
  if(c) c.style.display = debriefPeriod === 'custom' ? 'grid' : 'none';
}
function renderMarkdown(text){
  const lines = escapeHtml(text).split('\n');
  const inline = s => s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\*(.+?)\*/g, '<em>$1</em>');
  let html = '', inList = false, para = [];
  const flush = () => { if(para.length){ html += '<p>' + para.join('<br>') + '</p>'; para = []; } };
  for(const raw of lines){
    const line = raw.trim();
    if(line.startsWith('- ') || line.startsWith('* ')){
      flush(); if(!inList){ html += '<ul>'; inList = true; }
      html += '<li>' + inline(line.slice(2)) + '</li>'; continue;
    }
    if(inList){ html += '</ul>'; inList = false; }
    if(line.startsWith('#')){
      flush(); const lvl = Math.min(line.match(/^#+/)[0].length + 2, 5);
      html += '<h' + lvl + '>' + inline(line.replace(/^#+\s*/, '')) + '</h' + lvl + '>';
    } else if(line === '') flush();
    else para.push(inline(line));
  }
  if(inList) html += '</ul>';
  flush(); return html;
}
async function generateDebrief(force){
  const loading = document.getElementById('debriefLoading');
  const result  = document.getElementById('debriefResult');
  const go      = document.getElementById('debriefGo');
  let url = '/api/debrief?period=' + debriefPeriod + '&force=' + force + '&local_date=' + encodeURIComponent(localTodayISO());
  if(debriefPeriod === 'custom'){
    const s = document.getElementById('debriefStart').value, e = document.getElementById('debriefEnd').value;
    if(!s || !e){ showToast('Pick start and end dates'); return; }
    url += '&start=' + encodeURIComponent(s) + '&end=' + encodeURIComponent(e);
  }
  loading.style.display = 'block'; result.style.display = 'none'; go.disabled = true;
  try{
    const r = await fetch(url);
    const d = await r.json();
    loading.style.display = 'none'; go.disabled = false; result.style.display = 'block';
    const text = document.getElementById('debriefText');
    const meta = document.getElementById('debriefMeta');
    const badge = document.getElementById('debriefCached');
    const regen = document.getElementById('debriefRegen');
    badge.style.display = 'none'; regen.style.display = 'none'; meta.textContent = '';
    if(!r.ok){ text.textContent = d.detail || 'Request failed.'; return; }
    if(d.error){ text.textContent = d.error; return; }
    if(d.empty){ text.textContent = d.message; meta.textContent = d.start + ' → ' + d.end; return; }
    text.innerHTML = renderMarkdown(d.debrief);
    meta.textContent = d.start + ' → ' + d.end + ' · ' + d.model;
    badge.style.display = d.cached ? 'inline-block' : 'none';
    const ro = (typeof IS_READONLY !== 'undefined' && IS_READONLY);
    regen.style.display = ro ? 'none' : 'inline-block';
  } catch(err){
    loading.style.display = 'none'; go.disabled = false; result.style.display = 'block';
    document.getElementById('debriefText').textContent = 'Network error.';
  }
}
"""

# ════════════════════════════════════════════════════════════════
# VM WAKEUP CLIENT + SERVICE WORKER (CigarDuck.gif Waiting Screen)
# ════════════════════════════════════════════════════════════════

WAKEUP_JS = r"""/* TaxiLog v2 VM wakeup helper & Service Worker registration */
(function(){
  if(window.__tlWakeupInit) return;
  window.__tlWakeupInit = true;

  var GIF_URL = '/static/img/CigarDuck.gif';
  var FETCH_DELAY_MS = 600;
  var NAV_DELAY_MS = 500;
  var SKIP_PATHS = ['/api/health', '/api/customers/suggest', '/api/customers/lookup',
                    '/api/debrief', '/api/ask', '/api/parse-pickup',
                    '/api/admin/ai/test', '/api/admin/fleet-report',
                    '/api/restore/', '/api/admin/restore/'];

  // Register Service Worker after load so CigarDuck.gif is cached for future cold starts
  if('serviceWorker' in navigator){
    window.addEventListener('load', function(){
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function(){});
    });
  }

  var overlay = null;
  var imgLoaded = false;
  var pendingFetches = 0;
  var showTimer = null;
  var navTimer = null;

  function ensureOverlay(){
    if(overlay) return overlay;
    overlay = document.createElement('div');
    overlay.id = 'tl-wake-overlay';
    overlay.setAttribute('role', 'status');
    overlay.setAttribute('aria-live', 'polite');
    overlay.innerHTML = ''
      + '<div class="tl-wake-card">'
        + '<div class="tl-wake-media"><img id="tl-wake-img" alt="Loading TaxiLog"></div>'
        + '<div class="tl-wake-title" id="tl-wake-title">Warming up the engine&hellip;</div>'
        + '<div class="tl-wake-sub" id="tl-wake-sub">Hang tight while the server wakes up.</div>'
        + '<div class="tl-wake-bar"><div class="tl-wake-bar-fill"></div></div>'
      + '</div>';
    document.body.appendChild(overlay);
    return overlay;
  }

  function showOverlay(title, sub){
    var el = ensureOverlay();
    if(!imgLoaded){
      var img = el.querySelector('#tl-wake-img');
      if(img) img.src = GIF_URL;
      imgLoaded = true;
    }
    if(title) el.querySelector('#tl-wake-title').textContent = title;
    if(sub)   el.querySelector('#tl-wake-sub').textContent = sub;
    el.classList.add('show');
  }

  function hideOverlay(){
    clearTimeout(showTimer); showTimer = null;
    clearTimeout(navTimer);  navTimer  = null;
    if(overlay) overlay.classList.remove('show');
  }

  window.TaxiLogWakeup = { show: showOverlay, hide: hideOverlay };

  function shouldWatchFetch(input){
    try {
      var raw = typeof input === 'string' ? input : (input && input.url ? input.url : '');
      if(!raw) return false;
      var u = new URL(raw, window.location.origin);
      if(u.origin !== window.location.origin) return false;
      for(var i = 0; i < SKIP_PATHS.length; i++){
        if(u.pathname.indexOf(SKIP_PATHS[i]) === 0) return false;
      }
      return true;
    } catch(e){
      return false;
    }
  }

  // Wrap fetch to display the waiting GIF if an API request stalls (e.g. VM waking up after idle)
  var nativeFetch = window.fetch;
  if(typeof nativeFetch === 'function'){
    window.fetch = function(input, init){
      if(!shouldWatchFetch(input)) return nativeFetch.apply(this, arguments);
      pendingFetches++;
      if(!showTimer && (!overlay || !overlay.classList.contains('show'))){
        showTimer = setTimeout(function(){
          showTimer = null;
          if(pendingFetches > 0) showOverlay('Warming up the engine\u2026', 'Hang tight while the server wakes up.');
        }, FETCH_DELAY_MS);
      }
      var finish = function(){
        pendingFetches = Math.max(0, pendingFetches - 1);
        if(pendingFetches === 0){
          clearTimeout(showTimer); showTimer = null;
          if(overlay) overlay.classList.remove('show');
        }
      };
      return nativeFetch.apply(this, arguments).then(function(resp){
        finish();
        return resp;
      }, function(err){
        finish();
        throw err;
      });
    };
  }

  // Show waiting GIF on slow full-page form submissions (e.g. Sign In / Setup after idle)
  document.addEventListener('submit', function(e){
    if(e.defaultPrevented) return;
    var form = e.target;
    if(!form || form.tagName !== 'FORM') return;
    if(form.target && form.target !== '_self') return;
    clearTimeout(navTimer);
    navTimer = setTimeout(function(){
      showOverlay('Warming up the engine\u2026', 'Hang tight while the server wakes up.');
    }, NAV_DELAY_MS);
  }, false);

  // Fallback for slow page link clicks when SW isn't controlling the page yet
  document.addEventListener('click', function(e){
    if(e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if(!a) return;
    if(a.hasAttribute('download')) return;
    if(a.target && a.target !== '_self') return;
    var href = a.getAttribute('href') || '';
    if(!href || href.charAt(0) === '#' || href.indexOf('javascript:') === 0) return;
    try {
      var u = new URL(a.href, window.location.origin);
      if(u.origin !== window.location.origin) return;
      if(u.pathname.indexOf('/api/') === 0) return;
    } catch(err){ return; }
    clearTimeout(navTimer);
    navTimer = setTimeout(function(){
      showOverlay('Warming up the engine\u2026', 'Hang tight while the server wakes up.');
    }, 650);
  }, false);

  window.addEventListener('pageshow', hideOverlay);
  window.addEventListener('pagehide', function(){
    clearTimeout(navTimer); navTimer = null;
  });
})();
"""

SW_JS = r"""/* TaxiLog v2 Cold-Start Wakeup Service Worker */
const CACHE_NAME = 'taxilog-wakeup-v1';
const GIF_URL = '/static/img/CigarDuck.gif';
const HEALTH_PATH = '/api/health';
const COLD_START_MS = 1500;

let bypassUntil = 0;

const SPLASH_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Waking up TaxiLog&hellip;</title>
  <style>
    *,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
    body{
      font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
      background:#F6F5F0;color:#161614;min-height:100vh;
      display:flex;align-items:center;justify-content:center;padding:24px;
      -webkit-font-smoothing:antialiased;
    }
    .wake-card{
      background:#FFFFFF;border:1px solid #E3E0D7;border-radius:16px;
      padding:26px 24px 22px;width:100%;max-width:420px;text-align:center;
      box-shadow:0 16px 40px rgba(22,22,20,.08);
    }
    .wake-brand{display:inline-flex;align-items:center;gap:8px;margin-bottom:18px}
    .brand-mark{
      width:30px;height:30px;border-radius:8px;background:#1C1C1A;color:#D49B00;
      display:flex;align-items:center;justify-content:center;
    }
    .brand-mark svg{width:16px;height:16px}
    .brand-title{font-weight:700;font-size:17px;letter-spacing:-.02em}
    .brand-badge{
      font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
      font-size:10px;font-weight:600;text-transform:uppercase;
      padding:1px 5px;border-radius:4px;background:#F6F5F0;
      border:1px solid #E3E0D7;color:#6B6962;
    }
    .wake-media{
      width:100%;aspect-ratio:16/9;border-radius:11px;overflow:hidden;
      background:#1C1C1A;border:1px solid #E3E0D7;margin-bottom:16px;
    }
    .wake-media img{width:100%;height:100%;object-fit:cover;display:block}
    .wake-title{font-size:18px;font-weight:700;letter-spacing:-.02em;color:#161614}
    .wake-sub{font-size:13px;color:#6B6962;margin-top:6px;line-height:1.5}
    .wake-bar{
      height:5px;background:#F6F5F0;border:1px solid #E3E0D7;border-radius:99px;
      overflow:hidden;margin-top:16px;
    }
    .wake-bar-fill{
      width:38%;height:100%;background:#D49B00;border-radius:99px;
      animation:slide 1.3s ease-in-out infinite;
    }
    @keyframes slide{0%{transform:translateX(-110%)}100%{transform:translateX(360%)}}
    .wake-status{
      margin-top:10px;font-size:12px;color:#9A978E;
      font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
    }
    .wake-retry{
      margin-top:14px;display:inline-flex;align-items:center;justify-content:center;
      padding:8px 16px;border-radius:7px;border:none;background:#1C1C1A;color:#fff;
      font-size:13px;font-weight:600;cursor:pointer;
    }
  </style>
</head>
<body>
  <div class="wake-card">
    <div class="wake-brand">
      <div class="brand-mark" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <rect x="3" y="5" width="18" height="14" rx="2"/>
          <path d="M7 10h10M7 14h4"/>
        </svg>
      </div>
      <span class="brand-title">TaxiLog</span>
      <span class="brand-badge">v2</span>
    </div>
    <div class="wake-media">
      <img src="/static/img/CigarDuck.gif" alt="Waking up TaxiLog">
    </div>
    <h1 class="wake-title">Warming up the engine&hellip;</h1>
    <p class="wake-sub">The server was resting while idle. Hang tight &mdash; you&rsquo;ll be right in as soon as it&rsquo;s ready.</p>
    <div class="wake-bar"><div class="wake-bar-fill"></div></div>
    <div class="wake-status" id="wakeStatus">Starting server&hellip;</div>
    <button type="button" class="wake-retry" id="wakeRetry" style="display:none" onclick="retryNow()">Try Again</button>
  </div>
  <script>
    (function(){
      var started = Date.now();
      var done = false;
      var inFlight = false;
      var pingTimer = null;
      var statusEl = document.getElementById('wakeStatus');
      var retryBtn = document.getElementById('wakeRetry');

      function elapsed(){
        return Math.max(1, Math.round((Date.now() - started) / 1000));
      }

      function schedulePing(ms){
        clearTimeout(pingTimer);
        if(!done) pingTimer = setTimeout(ping, ms);
      }

      async function ping(){
        if(done || inFlight) return;
        clearTimeout(pingTimer);
        pingTimer = null;
        if(!navigator.onLine){
          statusEl.textContent = 'Offline \u2014 waiting for connection\u2026';
          retryBtn.style.display = 'inline-flex';
          schedulePing(2000);
          return;
        }
        inFlight = true;
        try {
          var ctrl = new AbortController();
          var t = setTimeout(function(){ ctrl.abort(); }, 15000);
          var r = await fetch('/api/health?_w=' + Date.now(), { cache: 'no-store', signal: ctrl.signal });
          clearTimeout(t);
          if(r.ok){
            done = true;
            clearInterval(tickTimer);
            statusEl.textContent = 'Ready! Opening TaxiLog\u2026';
            if(navigator.serviceWorker && navigator.serviceWorker.controller){
              navigator.serviceWorker.controller.postMessage({ type: 'WAKE_READY' });
            }
            setTimeout(function(){ window.location.reload(); }, 50);
            return;
          }
        } catch(e){}
        finally {
          inFlight = false;
        }
        var sec = elapsed();
        statusEl.textContent = 'Still starting up (' + sec + 's)\u2026';
        if(sec >= 20) retryBtn.style.display = 'inline-flex';
        schedulePing(1200);
      }

      window.retryNow = function(){
        clearTimeout(pingTimer);
        pingTimer = null;
        retryBtn.style.display = 'none';
        statusEl.textContent = 'Reconnecting\u2026';
        ping();
      };

      var tickTimer = setInterval(function(){
        if(!done && navigator.onLine){
          var sec = elapsed();
          if(sec >= 2) statusEl.textContent = 'Starting server (' + sec + 's)\u2026';
        }
      }, 1000);

      ping();
    })();
  </script>
</body>
</html>`;

function splashResponse(){
  return new Response(SPLASH_HTML, {
    status: 200,
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  });
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.add(GIF_URL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('message', (event) => {
  if(event.data && event.data.type === 'WAKE_READY'){
    bypassUntil = Date.now() + 20000;
  }
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if(req.method !== 'GET') return;

  const url = new URL(req.url);
  if(url.origin !== self.location.origin) return;

  // Serve CigarDuck.gif straight from local Cache Storage so it renders immediately while VM boots
  if(url.pathname === GIF_URL){
    event.respondWith(
      caches.match(GIF_URL).then((cached) => cached || fetch(req).then((resp) => {
        if(resp && resp.ok){
          const copy = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(GIF_URL, copy));
        }
        return resp;
      }))
    );
    return;
  }

  // Mark server awake as soon as /api/health returns 200
  if(url.pathname === HEALTH_PATH){
    event.respondWith(
      fetch(req).then((resp) => {
        if(resp && resp.ok) bypassUntil = Date.now() + 20000;
        return resp;
      })
    );
    return;
  }

  // Page navigations: race real response vs COLD_START_MS so warm loads never flash
  if(req.mode === 'navigate'
     && !url.pathname.startsWith('/api/')
     && !url.pathname.startsWith('/static/')
     && !url.pathname.startsWith('/admin/view/')
     && url.pathname !== '/sw.js'){
    if(Date.now() < bypassUntil){
      event.respondWith(fetch(req));
      return;
    }

    const netPromise = fetch(req);
    event.respondWith(new Promise((resolve) => {
      let settled = false;
      const timer = setTimeout(() => {
        if(settled) return;
        settled = true;
        // Keep the initial request alive so Cloud Run finishes spinning up
        event.waitUntil(
          netPromise.then(() => { bypassUntil = Date.now() + 20000; }).catch(() => {})
        );
        resolve(splashResponse());
      }, COLD_START_MS);

      netPromise.then((resp) => {
        if(settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(resp);
      }).catch(() => {
        if(settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(splashResponse());
      });
    }));
  }
});
"""

# ════════════════════════════════════════════════════════════════
# WRITE ASSETS TO DISK ON STARTUP
# ════════════════════════════════════════════════════════════════

_ASSETS = {
    "templates/base.html":           BASE_HTML,
    "templates/index.html":          INDEX_HTML,
    "templates/setup.html":          SETUP_HTML,
    "templates/debrief.html":        DEBRIEF_HTML,
    "templates/login.html":          LOGIN_HTML,
    "templates/register.html":       REGISTER_HTML,
    "templates/admin.html":          ADMIN_HTML,
    "templates/admin_register.html": ADMIN_REGISTER_HTML,
    "templates/admin_reset.html":    ADMIN_RESET_HTML,
    "templates/reset_password.html": RESET_PASSWORD_HTML,
    "static/css/style.css":          CSS,
    "static/js/app.js":              JS,
    "static/js/wakeup.js":           WAKEUP_JS,
}
for _rel, _content in _ASSETS.items():
    _p = BASE_DIR / _rel
    _p.parent.mkdir(parents=True, exist_ok=True)
    _p.write_text(_content, encoding="utf-8")

_DUCK_SRC = BASE_DIR / "CigarDuck.gif"
_DUCK_DST = BASE_DIR / "static" / "img" / "CigarDuck.gif"
if _DUCK_SRC.exists():
    _DUCK_DST.parent.mkdir(parents=True, exist_ok=True)
    if not _DUCK_DST.exists() or _DUCK_DST.stat().st_size != _DUCK_SRC.stat().st_size:
        shutil.copy2(_DUCK_SRC, _DUCK_DST)

# ════════════════════════════════════════════════════════════════
# CONFIG, AUTH & STORAGE HELPERS
# ════════════════════════════════════════════════════════════════

load_dotenv()

_INSECURE_DEFAULT_SECRET = "dev-only-insecure-key"
_MIN_PROD_SECRET_LEN     = 16
_SAFE_ID_RE              = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_MAX_JSON_UPLOAD_BYTES   = 10 * 1024 * 1024
_MAX_ZIP_UPLOAD_BYTES    = 25 * 1024 * 1024
_MAX_ZIP_ENTRY_BYTES     = 15 * 1024 * 1024
_MAX_ZIP_UNCOMPRESSED    = 50 * 1024 * 1024
_MAX_ZIP_ENTRIES         = 500
_UPLOAD_CHUNK_SIZE       = 64 * 1024

_GCS_BUCKET      = os.environ.get("GCS_BUCKET")
_SECRET_KEY      = os.environ.get("SECRET_KEY", _INSECURE_DEFAULT_SECRET)
_ADMIN_SECRET    = os.environ.get("ADMIN_SECRET", "")
_GOOGLE_MAPS_KEY = os.environ.get("GOOGLE_MAPS_KEY", "")
_ANTHROPIC_KEY   = os.environ.get("ANTHROPIC_API_KEY", "")
_GEMINI_KEY      = os.environ.get("GEMINI_API_KEY", "")
_signer          = URLSafeTimedSerializer(_SECRET_KEY)
_SESSION_MAX     = 86400 * 30
_VIEW_MAX        = 3600 * 4
_RESET_MAX       = 3600
_STORAGE_LOCK    = threading.RLock()
_VALID_PAY_MODES = ("standard", "gate", "commission", "owner")


def _validate_runtime_secrets(secret_key: Optional[str] = None,
                              is_prod: Optional[bool] = None):
    prod = bool(os.environ.get("GCS_BUCKET") or os.environ.get("K_SERVICE")) if is_prod is None else bool(is_prod)
    sec = (_SECRET_KEY if secret_key is None else secret_key) or ""
    if prod:
        if not sec.strip() or sec == _INSECURE_DEFAULT_SECRET or len(sec.strip()) < _MIN_PROD_SECRET_LEN:
            raise RuntimeError(
                "Refusing to start in production with missing, default, or weak SECRET_KEY "
                f"(must be at least {_MIN_PROD_SECRET_LEN} characters)."
            )
    env_fernet = (os.environ.get("AI_FERNET_KEY") or os.environ.get("FERNET_KEY") or "").strip()
    if env_fernet:
        try:
            Fernet(env_fernet.encode("utf-8"))
        except Exception as exc:
            raise RuntimeError("Invalid AI_FERNET_KEY / FERNET_KEY configured.") from exc
    elif prod:
        logging.warning(
            "AI_FERNET_KEY is not set; using domain-separated key derived from SECRET_KEY. "
            "Configure a dedicated AI_FERNET_KEY in production for key isolation."
        )


_validate_runtime_secrets()

_CLAUDE_MODEL       = "claude-sonnet-4-6"
_PARSE_MODEL        = "claude-opus-5"
_GEMINI_DEBRIEF_MOD = "gemini-3.8-flash"
_GEMINI_PARSE_MOD   = "gemini-3.5-flash-lite"


class StorageError(RuntimeError):
    """Raised when persistent storage cannot be read or updated safely."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _is_gcs_not_found(exc: Exception) -> bool:
    try:
        from google.api_core.exceptions import NotFound
        if isinstance(exc, NotFound):
            return True
    except Exception:
        pass
    return exc.__class__.__name__ == "NotFound" or getattr(exc, "code", None) == 404


def _is_gcs_precondition_failed(exc: Exception) -> bool:
    try:
        from google.api_core.exceptions import PreconditionFailed
        if isinstance(exc, PreconditionFailed):
            return True
    except Exception:
        pass
    return exc.__class__.__name__ == "PreconditionFailed" or getattr(exc, "code", None) == 412


def _gcs_read_json(blob_name: str, default_factory):
    try:
        blob = _gcs_client().bucket(_GCS_BUCKET).blob(blob_name)
        raw = blob.download_as_text()
        return json.loads(raw)
    except Exception as exc:
        if _is_gcs_not_found(exc):
            return default_factory()
        raise StorageError(f"Unable to read {blob_name} from cloud storage.") from exc


def _gcs_write_json(blob_name: str, data, if_generation_match: Optional[int] = None):
    try:
        blob = _gcs_client().bucket(_GCS_BUCKET).blob(blob_name)
        payload = json.dumps(data, indent=2, default=str)
        if if_generation_match is None:
            blob.upload_from_string(payload, content_type="application/json")
        else:
            blob.upload_from_string(payload, content_type="application/json",
                                    if_generation_match=if_generation_match)
    except Exception as exc:
        if _is_gcs_precondition_failed(exc):
            raise
        raise StorageError(f"Unable to write {blob_name} to cloud storage.") from exc


def _mutate_json(path: Path, mutator, driver_id: str = "", default_factory=list, blob_name: Optional[str] = None):
    """Safely perform an atomic read-modify-write locally or with GCS generation locking."""
    bname = blob_name or _blob(path.name, driver_id)
    if _GCS_BUCKET:
        for _ in range(3):
            blob = _gcs_client().bucket(_GCS_BUCKET).blob(bname)
            try:
                raw = blob.download_as_text()
                gen = blob.generation if blob.generation is not None else None
                data = json.loads(raw)
            except Exception as exc:
                if _is_gcs_not_found(exc):
                    gen = 0
                    data = default_factory()
                else:
                    raise StorageError(f"Unable to read {bname} from cloud storage.") from exc
            new_data, result = mutator(data)
            try:
                _gcs_write_json(bname, new_data, if_generation_match=gen)
                return result
            except Exception as exc:
                if _is_gcs_precondition_failed(exc):
                    continue
                raise
        raise StorageError(f"Concurrent update conflict on {bname}; please retry.")
    with _STORAGE_LOCK:
        p = _local(path, driver_id)
        if p.exists():
            try:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as exc:
                raise StorageError(f"Unable to read {p.name} from local storage.") from exc
        else:
            data = default_factory()
        new_data, result = mutator(data)
        _atomic_write_json(p, new_data)
        return result


def _get_fernet() -> MultiFernet:
    legacy = Fernet(base64.urlsafe_b64encode(hashlib.sha256(_SECRET_KEY.encode("utf-8")).digest()))
    domain_derived = Fernet(
        base64.urlsafe_b64encode(
            hmac.new(_SECRET_KEY.encode("utf-8"), b"taxilog-ai-key-encryption-v1", hashlib.sha256).digest()
        )
    )
    key_env = (os.environ.get("AI_FERNET_KEY") or os.environ.get("FERNET_KEY") or "").strip()
    if key_env:
        try:
            primary = Fernet(key_env.encode("utf-8"))
        except Exception as exc:
            raise RuntimeError("Invalid AI_FERNET_KEY / FERNET_KEY configured.") from exc
        return MultiFernet([primary, domain_derived, legacy])
    return MultiFernet([domain_derived, legacy])


def _encrypt_key(raw_key: str) -> str:
    raw_key = (raw_key or "").strip()
    if not raw_key:
        return ""
    return _get_fernet().encrypt(raw_key.encode("utf-8")).decode("utf-8")


def _decrypt_key(enc_key: str) -> str:
    enc_key = (enc_key or "").strip()
    if not enc_key:
        return ""
    try:
        return _get_fernet().decrypt(enc_key.encode("utf-8")).decode("utf-8")
    except Exception:
        return ""


def _read_ai_settings() -> dict:
    if _GCS_BUCKET:
        data = _gcs_read_json("ai_settings.json", dict)
    elif AI_SETTINGS_F.exists():
        try:
            with open(AI_SETTINGS_F, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            raise StorageError("Unable to read AI settings.") from exc
    else:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if "provider" not in data:
        if os.environ.get("ANTHROPIC_API_KEY"):
            data["provider"] = "claude"
        elif os.environ.get("GEMINI_API_KEY"):
            data["provider"] = "gemini"
        else:
            data["provider"] = "disabled"
    data.setdefault("claude_api_key_encrypted", "")
    data.setdefault("gemini_api_key_encrypted", "")
    return data


def _write_ai_settings(settings: dict):
    if _GCS_BUCKET:
        _gcs_write_json("ai_settings.json", settings)
        return
    with _STORAGE_LOCK:
        _atomic_write_json(AI_SETTINGS_F, settings)


def _reset_tokens_path() -> Path:
    return DATA_DIR / "reset_tokens.json"


def _prune_reset_tokens(tokens: dict) -> dict:
    if not isinstance(tokens, dict):
        return {}
    now = time.time()
    cleaned = {}
    for tok, meta in tokens.items():
        if isinstance(meta, dict):
            if float(meta.get("expires_at") or 0) > now and meta.get("uid"):
                cleaned[tok] = meta
        elif isinstance(meta, str) and meta:
            cleaned[tok] = {"uid": meta, "expires_at": now + _RESET_MAX}
    return cleaned


def _read_reset_tokens() -> dict:
    if _GCS_BUCKET:
        raw = _gcs_read_json("reset_tokens.json", dict)
    else:
        p = _reset_tokens_path()
        if not p.exists():
            return {}
        try:
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as exc:
            raise StorageError("Unable to read reset tokens.") from exc
    return _prune_reset_tokens(raw)


def _store_reset_token(token: str, uid: str):
    def _mut(data):
        tokens = _prune_reset_tokens(data)
        tokens[token] = {"uid": uid, "expires_at": time.time() + _RESET_MAX}
        return tokens, None

    _mutate_json(_reset_tokens_path(), _mut, default_factory=dict, blob_name="reset_tokens.json")


def _revoke_reset_token(token: str):
    def _mut(data):
        tokens = _prune_reset_tokens(data)
        tokens.pop(token, None)
        return tokens, None

    _mutate_json(_reset_tokens_path(), _mut, default_factory=dict, blob_name="reset_tokens.json")


def _revoke_reset_tokens_for_user(uid: str):
    def _mut(data):
        tokens = _prune_reset_tokens(data)
        kept = {k: v for k, v in tokens.items() if v.get("uid") != uid}
        return kept, None

    _mutate_json(_reset_tokens_path(), _mut, default_factory=dict, blob_name="reset_tokens.json")


def _get_active_ai_provider() -> str:
    settings = _read_ai_settings()
    provider = str(settings.get("provider", "disabled")).lower().strip()
    if provider in ("claude", "gemini"):
        return provider
    return "disabled"


def _get_claude_api_key() -> str:
    settings = _read_ai_settings()
    enc = settings.get("claude_api_key_encrypted", "")
    dec = _decrypt_key(enc)
    if dec:
        return dec
    return os.environ.get("ANTHROPIC_API_KEY", "") or _ANTHROPIC_KEY


def _get_gemini_api_key() -> str:
    settings = _read_ai_settings()
    enc = settings.get("gemini_api_key_encrypted", "")
    dec = _decrypt_key(enc)
    if dec:
        return dec
    return os.environ.get("GEMINI_API_KEY", "") or _GEMINI_KEY


def _is_ai_enabled() -> bool:
    provider = _get_active_ai_provider()
    if provider == "claude":
        return bool(_get_claude_api_key())
    elif provider == "gemini":
        return bool(_get_gemini_api_key())
    return False


def _get_active_model_name(task: str = "general") -> str:
    provider = _get_active_ai_provider()
    if provider == "gemini":
        return _GEMINI_PARSE_MOD if task == "quick_entry" else _GEMINI_DEBRIEF_MOD
    elif provider == "claude":
        return _PARSE_MODEL if task == "quick_entry" else _CLAUDE_MODEL
    return "none"


class AIError(Exception):
    """Raised when an AI request fails with a user-facing message."""


AskClaudeError = AIError


def ask_claude(system: str, user_content: str, max_tokens: int = 1500,
               model: Optional[str] = None, output_schema: Optional[dict] = None,
               effort: Optional[str] = None, api_key: Optional[str] = None) -> str:
    key = api_key or _get_claude_api_key()
    if not key:
        raise AIError("AI analysis not configured: Anthropic API key missing.")
    import anthropic as _anthropic
    model = model or _CLAUDE_MODEL
    client = _anthropic.Anthropic(api_key=key, timeout=60.0)
    output_config = {}
    if output_schema:
        output_config["format"] = {"type": "json_schema", "schema": output_schema}
    if effort:
        output_config["effort"] = effort
    extra = {"output_config": output_config} if output_config else {}
    try:
        msg = client.messages.create(
            model=model, max_tokens=max_tokens,
            messages=[{"role": "user", "content": user_content}],
            system=system, **extra,
        )
    except _anthropic.BadRequestError as e:
        detail = ""
        if isinstance(getattr(e, "body", None), dict):
            detail = (e.body.get("error") or {}).get("message", "") or ""
        if "credit balance" in detail.lower():
            raise AIError("AI request failed: Anthropic account is out of credits.")
        raise AIError(f"AI request failed: {detail}" if detail else "AI request rejected (400).")
    except _anthropic.AuthenticationError:
        raise AIError("AI request failed: invalid ANTHROPIC_API_KEY.")
    except _anthropic.APITimeoutError:
        raise AIError("AI request timed out. Try again.")
    except Exception as e:
        raise AIError(f"AI request failed: {e}")

    if msg.stop_reason == "refusal" or not msg.content:
        raise AIError("The AI declined to answer this request.")
    text = next((b.text for b in msg.content if getattr(b, "type", "text") == "text"), None)
    if text is None:
        raise AIError("The AI returned no text. Try again.")
    if msg.stop_reason == "max_tokens":
        if output_schema:
            raise AIError("AI response truncated. Try a shorter note.")
        text += "\n\n(Response cut off — exceeded token limit.)"
    return text


def _to_gemini_schema(schema: dict, types):
    type_map = {
        "string": types.Type.STRING,
        "number": types.Type.NUMBER,
        "integer": types.Type.INTEGER,
        "boolean": types.Type.BOOLEAN,
        "array": types.Type.ARRAY,
        "object": types.Type.OBJECT,
    }
    raw_type = str(schema.get("type", "string")).lower()
    gtype = type_map.get(raw_type, types.Type.STRING)
    kwargs = {"type": gtype}
    if gtype == types.Type.OBJECT:
        props = schema.get("properties") or {}
        kwargs["properties"] = {
            k: _to_gemini_schema(v, types) if isinstance(v, dict) else types.Schema(type=types.Type.STRING)
            for k, v in props.items()
        }
        req = schema.get("required")
        if isinstance(req, list):
            kwargs["required"] = req
    elif gtype == types.Type.ARRAY and isinstance(schema.get("items"), dict):
        kwargs["items"] = _to_gemini_schema(schema["items"], types)
    return types.Schema(**kwargs)


def ask_gemini(system: str, user_content: str, max_tokens: int = 1500,
               model: Optional[str] = None, output_schema: Optional[dict] = None,
               api_key: Optional[str] = None) -> str:
    key = api_key or _get_gemini_api_key()
    if not key:
        raise AIError("AI analysis not configured: Google AI (Gemini) API key missing.")
    from google import genai
    from google.genai import types

    model = model or _GEMINI_DEBRIEF_MOD
    client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=60_000))
    config_kwargs = {}
    if system:
        config_kwargs["system_instruction"] = system
    if max_tokens:
        config_kwargs["max_output_tokens"] = max_tokens
    if output_schema:
        config_kwargs["response_mime_type"] = "application/json"
        if isinstance(output_schema, dict):
            config_kwargs["response_schema"] = _to_gemini_schema(output_schema, types)
        else:
            config_kwargs["response_schema"] = output_schema

    try:
        config = types.GenerateContentConfig(**config_kwargs)
        resp = client.models.generate_content(
            model=model,
            contents=user_content,
            config=config,
        )
    except Exception as e:
        err = str(e)
        if "API_KEY_INVALID" in err or "invalid api key" in err.lower():
            raise AIError("AI request failed: invalid Google AI API key.")
        if "RESOURCE_EXHAUSTED" in err or "quota" in err.lower():
            raise AIError("AI request failed: Gemini quota exceeded.")
        if "timeout" in err.lower() or "timed out" in err.lower():
            raise AIError("AI request timed out. Try again.")
        raise AIError(f"AI request failed: {err}")

    finish_reason = ""
    if resp and getattr(resp, "candidates", None):
        fr = getattr(resp.candidates[0], "finish_reason", None)
        finish_reason = str(fr) if fr else ""

    text = None
    if resp is not None:
        try:
            text = resp.text
        except ValueError:
            text = None

    if not text:
        if "SAFETY" in finish_reason:
            raise AIError("The AI declined to answer this request due to safety filters.")
        if "MAX_TOKENS" in finish_reason and output_schema:
            raise AIError("AI response truncated. Try a shorter note.")
        raise AIError("The AI returned no text. Try again.")

    if "MAX_TOKENS" in finish_reason:
        if output_schema:
            raise AIError("AI response truncated. Try a shorter note.")
        text += "\n\n(Response cut off — exceeded token limit.)"

    return text


def ask_ai(system: str, user_content: str, max_tokens: int = 1500,
           task: str = "general", output_schema: Optional[dict] = None,
           effort: Optional[str] = None) -> str:
    provider = _get_active_ai_provider()
    if provider == "disabled":
        raise AIError("AI analysis is disabled in Admin settings.")
    if provider == "gemini":
        model = _GEMINI_PARSE_MOD if task == "quick_entry" else _GEMINI_DEBRIEF_MOD
        return ask_gemini(system=system, user_content=user_content, max_tokens=max_tokens,
                          model=model, output_schema=output_schema)
    elif provider == "claude":
        model = _PARSE_MODEL if task == "quick_entry" else _CLAUDE_MODEL
        return ask_claude(system=system, user_content=user_content, max_tokens=max_tokens,
                          model=model, output_schema=output_schema, effort=effort)
    else:
        raise AIError(f"Unknown AI provider: {provider}")


def test_ai_connection(provider: str, api_key: Optional[str] = None) -> dict:
    prov = (provider or "").lower().strip()
    if prov == "gemini":
        key = api_key or _get_gemini_api_key()
        if not key:
            return {"ok": False, "error": "No Gemini API key provided or configured."}
        try:
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=20_000))
            resp = client.models.generate_content(
                model=_GEMINI_PARSE_MOD,
                contents="Hello",
                config=types.GenerateContentConfig(max_output_tokens=10),
            )
            if resp and resp.text:
                return {"ok": True, "message": f"Connection verified successfully with {_GEMINI_PARSE_MOD}."}
            return {"ok": False, "error": "Model returned an empty response."}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    elif prov == "claude":
        key = api_key or _get_claude_api_key()
        if not key:
            return {"ok": False, "error": "No Claude API key provided or configured."}
        try:
            import anthropic as _anthropic
            client = _anthropic.Anthropic(api_key=key, timeout=20.0)
            msg = client.messages.create(
                model=_CLAUDE_MODEL,
                max_tokens=10,
                messages=[{"role": "user", "content": "Hello"}],
            )
            if msg and msg.content:
                return {"ok": True, "message": "Connection verified successfully with Claude."}
            return {"ok": False, "error": "Model returned an empty response."}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    else:
        return {"ok": False, "error": f"Unsupported provider: '{provider}'."}


@dataclass
class AuthCtx:
    user_id: str
    role: str
    effective_id: str
    is_impersonating: bool
    viewed_name: str


_MAX_PW_BYTES = 72


def _pw_too_long(password: str) -> bool:
    return len((password or "").encode("utf-8")) > _MAX_PW_BYTES


def _hash_pw(password: str) -> str:
    if _pw_too_long(password):
        raise ValueError("Password must be 72 bytes or fewer.")
    return _bcrypt_lib.hashpw(password.encode("utf-8"), _bcrypt_lib.gensalt()).decode("utf-8")


def _check_pw(password: str, hashed: str) -> bool:
    if not password or _pw_too_long(password):
        return False
    try:
        return _bcrypt_lib.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def _gcs_client():
    from google.cloud import storage
    return storage.Client()


def _validate_safe_id(raw_id: str, label: str = "id") -> str:
    val = str(raw_id or "")
    if not _SAFE_ID_RE.match(val):
        raise HTTPException(400, f"Invalid {label}.")
    return val


async def _read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    buf = bytearray()
    while True:
        chunk = await file.read(_UPLOAD_CHUNK_SIZE)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(413, f"Uploaded file exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).")
    return bytes(buf)


def _read_zip_entry_bounded(zf: zf_mod.ZipFile, info: zf_mod.ZipInfo,
                            remaining_budget: int, max_entry_bytes: int = _MAX_ZIP_ENTRY_BYTES) -> bytes:
    if info.file_size > max_entry_bytes or info.file_size > remaining_budget:
        raise HTTPException(413, "Backup ZIP entry exceeds maximum allowed uncompressed size.")
    limit = min(max_entry_bytes, remaining_budget)
    buf = bytearray()
    with zf.open(info, "r") as src:
        while True:
            chunk = src.read(_UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > limit:
                raise HTTPException(413, "Backup ZIP exceeds maximum allowed uncompressed size.")
    return bytes(buf)


def _blob(name: str, driver_id: str = "") -> str:
    if driver_id:
        safe_id = _validate_safe_id(driver_id, "driver_id")
        return f"{safe_id}/{name}"
    return name


def _local(path: Path, driver_id: str = "") -> Path:
    if driver_id:
        safe_id = _validate_safe_id(driver_id, "driver_id")
        root = path.parent.resolve()
        p = (path.parent / safe_id / path.name).resolve()
        if not p.is_relative_to(root):
            raise HTTPException(400, "Invalid driver_id.")
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return path


def _read(path: Path, driver_id: str = ""):
    if _GCS_BUCKET:
        return _gcs_read_json(_blob(path.name, driver_id), list)
    p = _local(path, driver_id)
    if not p.exists():
        return []
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        raise StorageError(f"Unable to read {p.name} from local storage.") from exc


def _write(path: Path, data, driver_id: str = ""):
    if _GCS_BUCKET:
        _gcs_write_json(_blob(path.name, driver_id), data)
        return
    with _STORAGE_LOCK:
        _atomic_write_json(_local(path, driver_id), data)


def _read_profile(driver_id: str = ""):
    if _GCS_BUCKET:
        data = _gcs_read_json(_blob(PROFILE_F.name, driver_id), dict)
        return data if isinstance(data, dict) else {}
    p = _local(PROFILE_F, driver_id)
    if not p.exists():
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        raise StorageError("Unable to read profile from local storage.") from exc


def _read_users() -> list:
    if _GCS_BUCKET:
        data = _gcs_read_json("users.json", list)
        return data if isinstance(data, list) else []
    p = DATA_DIR / "users.json"
    if not p.exists():
        return []
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as exc:
        raise StorageError("Unable to read users from local storage.") from exc


def _write_users(users: list):
    if _GCS_BUCKET:
        _gcs_write_json("users.json", users)
        return
    with _STORAGE_LOCK:
        _atomic_write_json(DATA_DIR / "users.json", users)


def _user_session_version(user: dict) -> int:
    try:
        return max(1, int(user.get("session_version") or 1))
    except (TypeError, ValueError):
        return 1


def _get_auth_ctx(request: Request) -> Optional[AuthCtx]:
    token = request.cookies.get("txl_sess")
    if not token:
        return None
    try:
        payload = _signer.loads(token, max_age=_SESSION_MAX)
    except Exception:
        return None
    if isinstance(payload, str):
        uid = payload
        cookie_sv = 1
    elif isinstance(payload, dict):
        uid = str(payload.get("uid") or "")
        try:
            cookie_sv = int(payload.get("sv") or 1)
        except (TypeError, ValueError):
            return None
    else:
        return None
    if not uid:
        return None
    users = _read_users()
    user = next((u for u in users if u.get("id") == uid), None)
    if not user or not user.get("active", True):
        return None
    if cookie_sv != _user_session_version(user):
        return None
    role = user.get("role", "driver")
    view_ctx = None
    if role == "admin":
        vtoken = request.cookies.get("txl_view")
        if vtoken:
            try:
                cand = _signer.loads(vtoken, max_age=_VIEW_MAX)
                if isinstance(cand, dict) and cand.get("driver_id"):
                    target_drv = next(
                        (u for u in users if u.get("id") == cand.get("driver_id") and u.get("role", "driver") == "driver"),
                        None,
                    )
                    if target_drv:
                        view_ctx = cand
            except Exception:
                view_ctx = None
    if view_ctx:
        return AuthCtx(user_id=uid, role=role, effective_id=view_ctx.get("driver_id", uid),
                       is_impersonating=True, viewed_name=view_ctx.get("driver_name", ""))
    return AuthCtx(user_id=uid, role=role, effective_id=uid, is_impersonating=False, viewed_name="")


def _set_csrf_cookie(response: Response, token: Optional[str] = None) -> str:
    tok = token or secrets.token_urlsafe(32)
    response.set_cookie("txl_csrf", tok, max_age=_SESSION_MAX,
                        httponly=False, samesite="lax", secure=bool(_GCS_BUCKET))
    return tok


def _get_or_create_csrf_token(request: Request) -> str:
    existing = getattr(request.state, "csrf_token", None)
    if existing:
        return existing
    tok = request.cookies.get("txl_csrf") or secrets.token_urlsafe(32)
    request.state.csrf_token = tok
    return tok


def _set_cookie(response: Response, user_id: str, role: str = "driver", session_version: int = 1):
    token = _signer.dumps({"uid": user_id, "role": role, "sv": int(session_version)})
    response.set_cookie("txl_sess", token, max_age=_SESSION_MAX,
                        httponly=True, samesite="lax", secure=bool(_GCS_BUCKET))
    _set_csrf_cookie(response)


def _set_view_cookie(response: Response, driver_id: str, driver_name: str):
    token = _signer.dumps({"driver_id": driver_id, "driver_name": driver_name})
    response.set_cookie("txl_view", token, max_age=_VIEW_MAX,
                        httponly=True, samesite="lax", secure=bool(_GCS_BUCKET))


def _clear_cookie(response: Response):
    response.delete_cookie("txl_sess")
    response.delete_cookie("txl_view")
    response.delete_cookie("txl_csrf")


def _ctx_tmpl(ctx: Optional[AuthCtx]) -> dict:
    if not ctx:
        return {"user_id": None, "role": None, "is_impersonating": False, "viewed_name": ""}
    return {"user_id": ctx.user_id, "role": ctx.role,
            "is_impersonating": ctx.is_impersonating, "viewed_name": ctx.viewed_name}


def _migrate_flat_data(driver_id: str):
    names = ["pickups.json", "customers.json", "expenses.json", "shifts.json", "profile.json"]
    if _GCS_BUCKET:
        bucket = _gcs_client().bucket(_GCS_BUCKET)
        for name in names:
            old = bucket.blob(name)
            if old.exists():
                new_name = f"{driver_id}/{name}"
                if not bucket.blob(new_name).exists():
                    bucket.copy_blob(old, bucket, new_name)
                old.delete()
    else:
        (DATA_DIR / driver_id).mkdir(exist_ok=True)
        for name in names:
            old = DATA_DIR / name
            new = DATA_DIR / driver_id / name
            if old.exists() and not new.exists():
                old.rename(new)


# ── Business Logic (1:1 parity with TaxiLog v1) ──────────────────
def _safe_float(v, default: float = 0.0) -> float:
    if v in (None, ""):
        return default
    try:
        num = float(v)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def _money(v, field_name: str = "amount", allow_negative: bool = False) -> float:
    if v in (None, ""):
        return 0.0
    try:
        num = float(v)
    except (TypeError, ValueError):
        raise HTTPException(400, f"Invalid {field_name}: must be a number.")
    if not math.isfinite(num):
        raise HTTPException(400, f"Invalid {field_name}: must be a finite number.")
    if not allow_negative and num < 0:
        raise HTTPException(400, f"Invalid {field_name}: cannot be negative.")
    return round(num, 2)


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON payload.")
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected JSON object.")
    return body


def owed_driver_amount(t: dict, profile: Optional[dict]) -> float:
    mode = (profile or {}).get("pay_mode", "standard")
    mc, mcr, mv = t["meter_cash"], t["meter_credit"], t["meter_voucher"]
    tc, tcr, tv = t["tip_cash"], t["tip_credit"], t["tip_voucher"]
    gt = t["grand_total"]
    if mode == "gate":
        if t.get("count", 0) == 0:
            return 0.0
        gate_fee = _safe_float((profile or {}).get("gate_fee"), 0.0)
        return round((mcr + mv) / 2 + tcr + tv - gate_fee, 2)
    elif mode == "commission":
        pct = _safe_float((profile or {}).get("company_pct"), 50.0) / 100
        return round((mc + mcr + mv) * (1 - pct) + (tc + tcr + tv), 2)
    elif mode == "owner":
        return round(gt, 2)
    return round(((mcr + mv) - mc) / 2 + tcr + tv, 2)


def driver_earnings_amount(t: dict, profile: Optional[dict], expense_total: float = 0.0) -> float:
    """Compute net take-home driver earnings without double-counting cash in commission/owner modes."""
    mode = (profile or {}).get("pay_mode", "standard")
    exp = _safe_float(expense_total, 0.0)
    owed = _safe_float(t.get("owed_driver"), 0.0)
    if mode in ("commission", "owner"):
        return round(owed - exp, 2)
    return round(owed + _safe_float(t.get("meter_cash"), 0.0) + _safe_float(t.get("tip_cash"), 0.0) - exp, 2)


def day_totals(recs, profile=None):
    t = {"meter_cash": 0, "meter_credit": 0, "meter_voucher": 0,
         "tip_cash": 0, "tip_credit": 0, "tip_voucher": 0, "grand_total": 0, "count": 0}
    for r in recs:
        pm   = (r.get("payment_method") or "").lower()
        tpm  = (r.get("tip_payment_method") or "").lower()
        tpm2 = (r.get("tip2_payment_method") or "").lower()
        m    = _safe_float(r.get("meter_total"), 0.0)
        tip  = _safe_float(r.get("tip"), 0.0)
        tip2 = _safe_float(r.get("tip2"), 0.0)
        if   pm == "cash":    t["meter_cash"] += m
        elif pm == "credit":  t["meter_credit"] += m
        elif pm == "voucher": t["meter_voucher"] += m
        if   tpm == "cash":    t["tip_cash"] += tip
        elif tpm == "credit":  t["tip_credit"] += tip
        elif tpm == "voucher": t["tip_voucher"] += tip
        if   tpm2 == "cash":    t["tip_cash"] += tip2
        elif tpm2 == "credit":  t["tip_credit"] += tip2
        elif tpm2 == "voucher": t["tip_voucher"] += tip2
        t["grand_total"] += _safe_float(r.get("calculated_total"), 0.0)
        t["count"] += 1
    result = {k: (round(v, 2) if k != "count" else v) for k, v in t.items()}
    result["owed_driver"] = owed_driver_amount(result, profile)
    return result


_BASELINE_EFFECTIVE_DATE = "0000-01-01"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _norm_opt_float(v) -> Optional[float]:
    if v in (None, ""):
        return None
    return round(_safe_float(v, 0.0), 2)


def _clean_pay_entry(entry: dict) -> Optional[dict]:
    if not isinstance(entry, dict):
        return None
    eff = str(entry.get("effective_date") or "").strip()
    if not _ISO_DATE_RE.match(eff):
        return None
    mode = str(entry.get("pay_mode") or "standard").strip().lower()
    if mode not in _VALID_PAY_MODES:
        mode = "standard"
    return {
        "effective_date": eff,
        "pay_mode": mode,
        "gate_fee": _norm_opt_float(entry.get("gate_fee")) if mode == "gate" else None,
        "company_pct": _norm_opt_float(entry.get("company_pct")) if mode == "commission" else None,
    }


def _normalized_pay_history(profile: Optional[dict]) -> list:
    prof = profile or {}
    raw = prof.get("pay_history")
    if not isinstance(raw, list) or not raw:
        return []
    by_date = {}
    for item in raw:
        cleaned = _clean_pay_entry(item)
        if cleaned:
            by_date[cleaned["effective_date"]] = cleaned
    return [by_date[d] for d in sorted(by_date)]


def _extract_pay_settings(rec: Optional[dict]) -> dict:
    r = rec or {}
    mode = str(r.get("pay_mode") or "standard").strip().lower()
    if mode not in _VALID_PAY_MODES:
        mode = "standard"
    return {
        "pay_mode": mode,
        "gate_fee": _norm_opt_float(r.get("gate_fee")) if mode == "gate" else None,
        "company_pct": _norm_opt_float(r.get("company_pct")) if mode == "commission" else None,
    }


def _pay_settings_for_date(profile: Optional[dict], day_str: Optional[str] = None) -> dict:
    prof = profile or {}
    hist = _normalized_pay_history(prof)
    if not hist:
        return _extract_pay_settings(prof)
    if not day_str or not _ISO_DATE_RE.match(str(day_str).strip()):
        return _extract_pay_settings(hist[-1])
    target = str(day_str).strip()
    chosen = hist[0]
    for ent in hist:
        if ent["effective_date"] <= target:
            chosen = ent
        else:
            break
    return _extract_pay_settings(chosen)


def period_totals(pickups: list, profile: Optional[dict], expenses: Optional[list] = None,
                  as_of_date: Optional[str] = None) -> dict:
    """Compute aggregated totals across one or more days using each day's effective pay settings."""
    prof = profile or {}
    exp_tot = round(sum(_safe_float(e.get("amount"), 0.0) for e in (expenses or []) if isinstance(e, dict)), 2)

    if not pickups:
        day_prof = _pay_settings_for_date(prof, as_of_date)
        t = day_totals([], day_prof)
        t["expense_total"] = exp_tot
        t["net_earnings"] = round(t["owed_driver"] - exp_tot, 2)
        t["driver_earnings"] = driver_earnings_amount(t, day_prof, exp_tot)
        t["pay_mode"] = day_prof.get("pay_mode", "standard")
        return t

    pmap = {}
    for p in pickups:
        pmap.setdefault(p.get("pickup_date", "") or (as_of_date or ""), []).append(p)

    agg = {"meter_cash": 0.0, "meter_credit": 0.0, "meter_voucher": 0.0,
           "tip_cash": 0.0, "tip_credit": 0.0, "tip_voucher": 0.0,
           "grand_total": 0.0, "count": 0, "owed_driver": 0.0}
    pre_exp_earnings = 0.0
    modes_seen = []

    for d in sorted(pmap):
        day_prof = _pay_settings_for_date(prof, d or as_of_date)
        dt = day_totals(pmap[d], day_prof)
        for k in ("meter_cash", "meter_credit", "meter_voucher",
                  "tip_cash", "tip_credit", "tip_voucher", "grand_total", "owed_driver"):
            agg[k] += dt[k]
        agg["count"] += dt["count"]
        pre_exp_earnings += driver_earnings_amount(dt, day_prof, 0.0)
        m = day_prof.get("pay_mode", "standard")
        if m not in modes_seen:
            modes_seen.append(m)

    t = {k: (round(v, 2) if k != "count" else v) for k, v in agg.items()}
    t["expense_total"] = exp_tot
    t["net_earnings"] = round(t["owed_driver"] - exp_tot, 2)
    t["driver_earnings"] = round(pre_exp_earnings - exp_tot, 2)
    t["pay_mode"] = modes_seen[0] if len(modes_seen) == 1 else "mixed"
    return t


def _shift_hours(shift: dict) -> float:
    st = str(shift.get("start_time") or "").strip()
    et = str(shift.get("end_time") or "").strip()
    if not st or not et or ":" not in st or ":" not in et:
        return 0.0
    try:
        sh, sm = (int(x) for x in st.split(":")[:2])
        eh, em = (int(x) for x in et.split(":")[:2])
    except ValueError:
        return 0.0
    diff = (eh * 60 + em) - (sh * 60 + sm)
    if diff < 0:
        diff += 1440
    return round(diff / 60.0, 2)


def _summarize_shifts(shifts: list) -> dict:
    valid = [s for s in (shifts or []) if isinstance(s, dict)]
    total_miles = round(sum(_safe_float(s.get("miles"), 0.0) for s in valid), 1)
    total_hours = round(sum(_shift_hours(s) for s in valid), 2)
    return {"shift_count": len(valid), "total_miles": total_miles, "total_hours": total_hours}


def calc_total(meter: float, tip: float, tip2: float = 0.0) -> float:
    return round((meter or 0) + (tip or 0) + (tip2 or 0), 2)


def upsert_customer(name, address, city, phone, driver_id: str = ""):
    if not name:
        return

    def _mut(customers):
        if not isinstance(customers, list):
            customers = []
        match = next((c for c in customers if phone and c.get("phone") == phone), None)
        if not match:
            match = next((c for c in customers if c.get("name", "").lower() == name.lower()), None)
        if match:
            if name:    match["name"] = name
            if address: match["street_address"] = address
            if city:    match["city"] = city
            if phone:   match["phone"] = phone
        else:
            customers.append({"id": str(uuid.uuid4()), "name": name,
                              "street_address": address or "", "city": city or "", "phone": phone or ""})
        return customers, None

    _mutate_json(CUSTOMERS_F, _mut, driver_id=driver_id, default_factory=list)


def _pdf_doc(buf, margin: float):
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate
    return SimpleDocTemplate(buf, pagesize=letter,
                             leftMargin=margin*inch, rightMargin=margin*inch,
                             topMargin=margin*inch, bottomMargin=margin*inch)


def _pdf_response(buf, filename: str):
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/pdf",
                             headers={"Content-Disposition": f"attachment; filename={filename}"})


# ════════════════════════════════════════════════════════════════
# FASTAPI APP + ROUTES
# ════════════════════════════════════════════════════════════════

async def _verify_csrf(request: Request):
    if request.method.upper() in ("GET", "HEAD", "OPTIONS", "TRACE"):
        return

    # 1. Browser Fetch Metadata check
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
        raise HTTPException(403, "CSRF validation failed (cross-site request).")

    # 2. Origin / Referer same-origin verification
    expected_host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    ).split(",")[0].strip().lower()
    expected_proto = (
        request.headers.get("x-forwarded-proto")
        or request.url.scheme
    ).split(",")[0].strip().lower()

    origin = (request.headers.get("origin") or "").strip()
    referer = (request.headers.get("referer") or "").strip()
    if origin:
        if origin.lower() == "null":
            raise HTTPException(403, "CSRF validation failed (null origin).")
        parsed = urlparse(origin)
        if parsed.netloc.lower() != expected_host or (expected_proto == "https" and parsed.scheme.lower() != "https"):
            raise HTTPException(403, "CSRF validation failed (origin mismatch).")
    elif referer:
        parsed = urlparse(referer)
        if parsed.netloc.lower() != expected_host or (expected_proto == "https" and parsed.scheme.lower() != "https"):
            raise HTTPException(403, "CSRF validation failed (referer mismatch).")

    # 3. Double-submit CSRF token check (required on all authenticated mutating requests,
    #    and on unauthenticated form posts when a CSRF cookie has already been issued)
    has_session = bool(request.cookies.get("txl_sess"))
    cookie_csrf = request.cookies.get("txl_csrf") or ""
    if not has_session and not cookie_csrf:
        return

    submitted = (request.headers.get("x-csrf-token") or "").strip()
    if not submitted:
        ctype = (request.headers.get("content-type") or "").lower()
        if ctype.startswith("application/x-www-form-urlencoded"):
            form = await request.form()
            submitted = str(form.get("csrf_token") or "").strip()

    if not cookie_csrf or not submitted or not hmac.compare_digest(cookie_csrf, submitted):
        raise HTTPException(403, "CSRF validation failed.")


def _is_prod() -> bool:
    return bool(os.environ.get("GCS_BUCKET") or os.environ.get("K_SERVICE"))


def _base_url(request: Request) -> str:
    configured = (os.environ.get("APP_BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


_IS_PROD = _is_prod()
app = FastAPI(
    title="TaxiLog v2",
    dependencies=[Depends(_verify_csrf)],
    docs_url=None if _IS_PROD else "/docs",
    redoc_url=None if _IS_PROD else "/redoc",
    openapi_url=None if _IS_PROD else "/openapi.json",
)
app.mount("/static", StaticFiles(directory=str((BASE_DIR / "static").resolve())), name="static")
templates = Jinja2Templates(directory=str((BASE_DIR / "templates").resolve()))


@app.middleware("http")
async def _security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
    )
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip().lower()
    if _is_prod() or proto == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.exception_handler(StorageError)
async def _storage_error_handler(request: Request, exc: StorageError):
    return JSONResponse(status_code=503, content={"detail": str(exc) or "Storage temporarily unavailable."})


def _tmpl(name, request, ctx):
    csrf_tok = _get_or_create_csrf_token(request)
    full_ctx = {**ctx, "csrf_token": csrf_tok}
    params = list(_inspect.signature(templates.TemplateResponse).parameters)
    if params[0] == "self":
        params = params[1:]
    if params[0] == "request":
        resp = templates.TemplateResponse(request, name, full_ctx)
    else:
        resp = templates.TemplateResponse(name, {"request": request, **full_ctx})
    if request.cookies.get("txl_csrf") != csrf_tok:
        _set_csrf_cookie(resp, csrf_tok)
    return resp


def _auth(request: Request) -> str:
    ctx = _get_auth_ctx(request)
    if not ctx:
        raise HTTPException(401, "Not authenticated")
    return ctx.effective_id


def _auth_write(request: Request) -> str:
    ctx = _get_auth_ctx(request)
    if not ctx:
        raise HTTPException(401, "Not authenticated")
    if ctx.is_impersonating:
        raise HTTPException(403, "Read-only — viewing another driver's account.")
    return ctx.effective_id


def _require_admin(request: Request) -> AuthCtx:
    ctx = _get_auth_ctx(request)
    if not ctx:
        raise HTTPException(401, "Not authenticated")
    if ctx.role != "admin":
        raise HTTPException(403, "Admin access required")
    return ctx


# ── Health & Wakeup Service Worker ───────────────────────────────
@app.get("/api/health")
async def health_check():
    return Response(
        content='{"ok":true}',
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/sw.js")
async def service_worker():
    return Response(
        content=SW_JS,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


# ── Auth Routes ──────────────────────────────────────────────────
@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    ctx = _get_auth_ctx(request)
    if ctx:
        return RedirectResponse("/admin" if ctx.role == "admin" else "/", status_code=303)
    success = "Password reset successfully. Please sign in." if request.query_params.get("reset") == "1" else None
    return _tmpl("login.html", request, {"error": None, "success": success, "allow_register": True})


@app.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    username = username.strip()
    users = _read_users()
    user = next((u for u in users if u["username"].lower() == username.lower()), None)
    if not user or not _check_pw(password, user["password_hash"]):
        return _tmpl("login.html", request, {"error": "Invalid username or password.", "allow_register": True})
    if not user.get("active", True):
        return _tmpl("login.html", request, {"error": "This account has been deactivated.", "allow_register": True})
    role = user.get("role", "driver")
    resp = RedirectResponse("/admin" if role == "admin" else "/", status_code=303)
    _set_cookie(resp, user["id"], role, _user_session_version(user))
    return resp


@app.get("/register", response_class=HTMLResponse)
async def register_page(request: Request):
    ctx = _get_auth_ctx(request)
    if ctx:
        return RedirectResponse("/admin" if ctx.role == "admin" else "/", status_code=303)
    return _tmpl("register.html", request, {"error": None, "is_first": len(_read_users()) == 0})


@app.post("/register", response_class=HTMLResponse)
async def register_submit(request: Request, username: str = Form(...),
                          password: str = Form(...), confirm: str = Form(...)):
    username = username.strip()
    users = _read_users()
    if not username:
        return _tmpl("register.html", request, {"error": "Username is required.", "is_first": len(users) == 0})
    if password != confirm:
        return _tmpl("register.html", request, {"error": "Passwords do not match.", "is_first": len(users) == 0})
    if len(password) < 6:
        return _tmpl("register.html", request, {"error": "Password must be at least 6 characters.", "is_first": len(users) == 0})
    if _pw_too_long(password):
        return _tmpl("register.html", request, {"error": "Password must be 72 bytes or fewer.", "is_first": len(users) == 0})
    pw_hash = _hash_pw(password)

    def _mut(cur_users):
        if not isinstance(cur_users, list):
            cur_users = []
        if any(u["username"].lower() == username.lower() for u in cur_users):
            return cur_users, (None, len(cur_users) == 0)
        is_first_local = len(cur_users) == 0
        rec = {"id": str(uuid.uuid4()), "username": username, "password_hash": pw_hash,
               "role": "driver", "active": True, "session_version": 1, "created_at": _utc_now()}
        cur_users.append(rec)
        return cur_users, (rec, is_first_local)

    new_user, is_first = _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    if new_user is None:
        return _tmpl("register.html", request, {"error": "Username already taken.", "is_first": is_first})
    if is_first:
        _migrate_flat_data(new_user["id"])
    resp = RedirectResponse("/setup", status_code=303)
    _set_cookie(resp, new_user["id"], "driver", 1)
    return resp


@app.post("/logout")
async def logout():
    resp = RedirectResponse("/login", status_code=303)
    _clear_cookie(resp)
    return resp


@app.post("/api/change-password")
async def change_password(request: Request):
    ctx = _get_auth_ctx(request)
    if not ctx:
        raise HTTPException(401, "Not authenticated")
    body = await _json_body(request)
    new_pw = str(body.get("new_password") or "")
    cur_pw = str(body.get("current_password") or "")
    if len(new_pw) < 6:
        raise HTTPException(400, "New password must be at least 6 characters.")
    if _pw_too_long(new_pw):
        raise HTTPException(400, "New password must be 72 bytes or fewer.")
    new_hash = _hash_pw(new_pw)

    def _mut(users):
        user = next((u for u in users if u["id"] == ctx.user_id), None)
        if not user or not _check_pw(cur_pw, user["password_hash"]):
            raise HTTPException(400, "Current password is incorrect.")
        user["password_hash"] = new_hash
        new_sv = _user_session_version(user) + 1
        user["session_version"] = new_sv
        return users, (user.get("role", "driver"), new_sv)

    role, new_sv = _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    resp = JSONResponse({"ok": True})
    _set_cookie(resp, ctx.user_id, role, new_sv)
    return resp


@app.get("/admin/reset", response_class=HTMLResponse)
async def admin_reset_get(request: Request):
    _require_admin(request)
    return _tmpl("admin_reset.html", request, {"error": None, "reset_url": None})


@app.post("/admin/reset", response_class=HTMLResponse)
async def admin_reset_post(request: Request, username: str = Form(...)):
    _require_admin(request)
    username = username.strip()
    user = next((u for u in _read_users() if u["username"].lower() == username.lower()), None)
    if not user:
        return _tmpl("admin_reset.html", request, {"error": f"Username '{username}' not found.", "reset_url": None})
    token = _signer.dumps(user["id"], salt="password-reset")
    _store_reset_token(token, user["id"])
    reset_url = _base_url(request) + f"/reset-password?token={token}"
    return _tmpl("admin_reset.html", request, {"error": None, "reset_url": reset_url})


@app.get("/reset-password", response_class=HTMLResponse)
async def reset_password_get(request: Request):
    token = request.query_params.get("token", "")
    tokens = _read_reset_tokens()
    if not token or token not in tokens:
        return _tmpl("reset_password.html", request, {"error": "Invalid or used reset link.", "token": "", "form_error": None})
    try:
        _signer.loads(token, salt="password-reset", max_age=_RESET_MAX)
    except (SignatureExpired, BadSignature):
        _revoke_reset_token(token)
        return _tmpl("reset_password.html", request, {"error": "This reset link has expired.", "token": "", "form_error": None})
    return _tmpl("reset_password.html", request, {"error": None, "token": token, "form_error": None})


@app.post("/reset-password", response_class=HTMLResponse)
async def reset_password_post(request: Request, token: str = Form(...),
                              new_password: str = Form(...), new_password2: str = Form(...)):
    tokens = _read_reset_tokens()
    if token not in tokens:
        return _tmpl("reset_password.html", request, {"error": "Invalid or used link.", "token": "", "form_error": None})
    try:
        uid = _signer.loads(token, salt="password-reset", max_age=_RESET_MAX)
    except (SignatureExpired, BadSignature):
        _revoke_reset_token(token)
        return _tmpl("reset_password.html", request, {"error": "Link expired.", "token": "", "form_error": None})
    if len(new_password) < 6 or new_password != new_password2:
        return _tmpl("reset_password.html", request, {"error": None, "token": token, "form_error": "Passwords must match (min 6 chars)."})
    if _pw_too_long(new_password):
        return _tmpl("reset_password.html", request, {"error": None, "token": token, "form_error": "Password must be 72 bytes or fewer."})
    new_hash = _hash_pw(new_password)

    def _mut(users):
        user = next((u for u in users if u["id"] == uid), None)
        if not user:
            return users, False
        user["password_hash"] = new_hash
        user["session_version"] = _user_session_version(user) + 1
        return users, True

    updated = _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    if not updated:
        return _tmpl("reset_password.html", request, {"error": "Account not found.", "token": "", "form_error": None})
    _revoke_reset_tokens_for_user(uid)
    return RedirectResponse("/login?reset=1", status_code=303)


# ── Admin Routes ─────────────────────────────────────────────────
@app.get("/admin/register", response_class=HTMLResponse)
async def admin_register_page(request: Request):
    if not _ADMIN_SECRET:
        raise HTTPException(404, "Not found")
    return _tmpl("admin_register.html", request, {"error": None})


@app.post("/admin/register", response_class=HTMLResponse)
async def admin_register_submit(request: Request, username: str = Form(...), password: str = Form(...),
                                confirm: str = Form(...), admin_secret: str = Form(...)):
    if not _ADMIN_SECRET:
        raise HTTPException(404, "Not found")
    username = username.strip()
    if admin_secret != _ADMIN_SECRET:
        return _tmpl("admin_register.html", request, {"error": "Invalid admin secret."})
    if not username:
        return _tmpl("admin_register.html", request, {"error": "Username is required."})
    if password != confirm or len(password) < 6:
        return _tmpl("admin_register.html", request, {"error": "Passwords must match (min 6 chars)."})
    if _pw_too_long(password):
        return _tmpl("admin_register.html", request, {"error": "Password must be 72 bytes or fewer."})
    pw_hash = _hash_pw(password)

    def _mut(users):
        if any(u["username"].lower() == username.lower() for u in users):
            return users, None
        rec = {"id": str(uuid.uuid4()), "username": username, "password_hash": pw_hash,
               "role": "admin", "active": True, "session_version": 1, "created_at": _utc_now()}
        users.append(rec)
        return users, rec

    new_user = _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    if not new_user:
        return _tmpl("admin_register.html", request, {"error": "Username already taken."})
    resp = RedirectResponse("/admin", status_code=303)
    _set_cookie(resp, new_user["id"], "admin", 1)
    return resp


@app.get("/admin", response_class=HTMLResponse)
async def admin_dashboard(request: Request):
    ctx = _require_admin(request)
    users = _read_users()
    active_drivers, inactive_drivers, admins = [], [], []
    profiles_by_id = {}
    for u in users:
        profile = _read_profile(u["id"])
        profiles_by_id[u["id"]] = profile
        entry = {**u, "profile_name": profile.get("driver_name", "") if profile else ""}
        if u.get("role") == "admin":
            admins.append(entry)
        elif u.get("active", True):
            active_drivers.append(entry)
        else:
            inactive_drivers.append(entry)
    today_str = date.today().isoformat()
    today_rows = []
    fleet_today = {"count": 0, "meter": 0.0, "tips": 0.0, "grand_total": 0.0,
                   "owed_driver": 0.0, "expense_total": 0.0, "driver_earnings": 0.0}
    for drv in active_drivers:
        prof = profiles_by_id.get(drv["id"], {})
        pt = [p for p in _read(PICKUPS_F, drv["id"]) if p.get("pickup_date") == today_str]
        et = [e for e in _read(EXPENSES_F, drv["id"]) if e.get("date") == today_str]
        t = period_totals(pt, prof, et)
        m_tot = round(t["meter_cash"] + t["meter_credit"] + t["meter_voucher"], 2)
        tip_tot = round(t["tip_cash"] + t["tip_credit"] + t["tip_voucher"], 2)
        today_rows.append({"driver_name": drv["profile_name"] or drv["username"], "count": t["count"],
                           "meter_total": m_tot, "tip_total": tip_tot, "grand_total": t["grand_total"],
                           "owed_driver": t["owed_driver"], "expense_total": t["expense_total"],
                           "driver_earnings": t["driver_earnings"]})
        fleet_today["count"] += t["count"]
        fleet_today["meter"] += m_tot
        fleet_today["tips"] += tip_tot
        fleet_today["grand_total"] += t["grand_total"]
        fleet_today["owed_driver"] += t["owed_driver"]
        fleet_today["expense_total"] += t["expense_total"]
        fleet_today["driver_earnings"] += t["driver_earnings"]
    fleet_today = {k: round(v, 2) if isinstance(v, float) else v for k, v in fleet_today.items()}
    ai_settings = _read_ai_settings()
    claude_k = _get_claude_api_key()
    gemini_k = _get_gemini_api_key()
    has_claude = bool(claude_k)
    has_gemini = bool(gemini_k)
    claude_src = "stored" if ai_settings.get("claude_api_key_encrypted") else ("env" if os.environ.get("ANTHROPIC_API_KEY") else "none")
    gemini_src = "stored" if ai_settings.get("gemini_api_key_encrypted") else ("env" if os.environ.get("GEMINI_API_KEY") else "none")
    claude_mask = ("••••••••" + claude_k[-4:]) if len(claude_k) >= 4 else ("••••" if claude_k else "")
    gemini_mask = ("••••••••" + gemini_k[-4:]) if len(gemini_k) >= 4 else ("••••" if gemini_k else "")
    reset_url = ""
    reset_for = ""
    flash_tok = request.cookies.get("txl_reset_flash")
    if flash_tok:
        try:
            flash_data = _signer.loads(flash_tok, salt="reset-flash", max_age=120)
            if isinstance(flash_data, dict):
                reset_url = str(flash_data.get("reset_url") or "")
                reset_for = str(flash_data.get("reset_for") or "")
        except Exception:
            pass
    resp = _tmpl("admin.html", request, {
        "active_drivers": active_drivers, "inactive_drivers": inactive_drivers, "admins": admins,
        "current_user_id": ctx.user_id, "today_str": today_str, "today_rows": today_rows,
        "fleet_today": fleet_today, "msg": request.query_params.get("msg"),
        "msg_type": request.query_params.get("msg_type", "ok"),
        "reset_url": reset_url,
        "reset_for": reset_for,
        "ai_provider": _get_active_ai_provider(),
        "has_claude_key": has_claude,
        "claude_key_source": claude_src,
        "claude_key_masked": claude_mask,
        "has_gemini_key": has_gemini,
        "gemini_key_source": gemini_src,
        "gemini_key_masked": gemini_mask,
        **_ctx_tmpl(ctx)
    })
    if flash_tok:
        resp.delete_cookie("txl_reset_flash")
    return resp


@app.post("/admin/ai-settings")
async def admin_ai_settings_post(request: Request,
                                 provider: str = Form("disabled"),
                                 claude_api_key: str = Form(""),
                                 gemini_api_key: str = Form(""),
                                 action: str = Form("save")):
    _require_admin(request)
    settings = _read_ai_settings()
    if action == "clear_claude":
        settings["claude_api_key_encrypted"] = ""
        _write_ai_settings(settings)
        return RedirectResponse("/admin?msg=Claude+API+key+cleared&msg_type=ok", status_code=303)
    if action == "clear_gemini":
        settings["gemini_api_key_encrypted"] = ""
        _write_ai_settings(settings)
        return RedirectResponse("/admin?msg=Gemini+API+key+cleared&msg_type=ok", status_code=303)

    prov = provider.lower().strip()
    if prov in ("disabled", "claude", "gemini"):
        settings["provider"] = prov
    else:
        settings["provider"] = "disabled"

    if claude_api_key.strip():
        settings["claude_api_key_encrypted"] = _encrypt_key(claude_api_key.strip())
    if gemini_api_key.strip():
        settings["gemini_api_key_encrypted"] = _encrypt_key(gemini_api_key.strip())

    _write_ai_settings(settings)
    return RedirectResponse("/admin?msg=AI+settings+saved+successfully&msg_type=ok", status_code=303)


@app.post("/api/admin/ai/test")
async def admin_ai_test_api(request: Request):
    _require_admin(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    provider = str(body.get("provider", "")).strip()
    api_key = str(body.get("api_key", "")).strip() or None
    return test_ai_connection(provider, api_key=api_key)


@app.post("/admin/create-admin")
async def admin_create_admin(request: Request, username: str = Form(...),
                             password: str = Form(...), confirm: str = Form(...)):
    _require_admin(request)
    username = username.strip()
    if not username or len(password) < 6 or password != confirm:
        return RedirectResponse("/admin?msg=Invalid+credentials&msg_type=err", status_code=303)
    if _pw_too_long(password):
        return RedirectResponse("/admin?msg=Password+must+be+72+bytes+or+fewer&msg_type=err", status_code=303)
    pw_hash = _hash_pw(password)

    def _mut(users):
        if any(u["username"].lower() == username.lower() for u in users):
            return users, False
        users.append({"id": str(uuid.uuid4()), "username": username, "password_hash": pw_hash,
                      "role": "admin", "active": True, "session_version": 1, "created_at": _utc_now()})
        return users, True

    created = _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    if not created:
        return RedirectResponse("/admin?msg=Username+taken&msg_type=err", status_code=303)
    return RedirectResponse(f"/admin?msg={quote('Admin created: ' + username)}&msg_type=ok", status_code=303)


@app.post("/admin/driver/{driver_id}/reset")
async def admin_driver_reset(driver_id: str, request: Request):
    _require_admin(request)
    driver_id = _validate_safe_id(driver_id, "driver_id")
    user = next((u for u in _read_users() if u["id"] == driver_id), None)
    if not user:
        raise HTTPException(404, "Driver not found")
    token = _signer.dumps(user["id"], salt="password-reset")
    _store_reset_token(token, user["id"])
    reset_url = _base_url(request) + f"/reset-password?token={token}"
    flash_val = _signer.dumps({"reset_url": reset_url, "reset_for": user["username"]}, salt="reset-flash")
    resp = RedirectResponse("/admin", status_code=303)
    resp.set_cookie("txl_reset_flash", flash_val, max_age=120,
                    httponly=True, samesite="lax", secure=bool(_GCS_BUCKET))
    return resp


@app.post("/admin/view/{driver_id}")
async def admin_view_driver(driver_id: str, request: Request):
    _require_admin(request)
    driver_id = _validate_safe_id(driver_id, "driver_id")
    user = next((u for u in _read_users() if u["id"] == driver_id and u.get("role", "driver") == "driver"), None)
    if not user:
        raise HTTPException(404, "Driver not found")
    prof = _read_profile(driver_id)
    resp = RedirectResponse("/", status_code=303)
    _set_view_cookie(resp, driver_id, prof.get("driver_name", user["username"]) if prof else user["username"])
    return resp


@app.post("/admin/exit-view")
async def admin_exit_view(request: Request):
    ctx = _get_auth_ctx(request)
    if not ctx or ctx.role != "admin":
        return RedirectResponse("/login", status_code=303)
    resp = RedirectResponse("/admin", status_code=303)
    resp.delete_cookie("txl_view")
    return resp


@app.post("/admin/deactivate/{user_id}")
async def admin_deactivate(user_id: str, request: Request):
    ctx = _require_admin(request)
    user_id = _validate_safe_id(user_id, "user_id")
    if user_id == ctx.user_id:
        raise HTTPException(400, "Cannot deactivate yourself.")

    def _mut(users):
        user = next((u for u in users if u["id"] == user_id), None)
        if not user:
            raise HTTPException(404, "Not found")
        user["active"] = False
        user["session_version"] = _user_session_version(user) + 1
        return users, None

    _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/reactivate/{user_id}")
async def admin_reactivate(user_id: str, request: Request):
    _require_admin(request)
    user_id = _validate_safe_id(user_id, "user_id")

    def _mut(users):
        user = next((u for u in users if u["id"] == user_id), None)
        if not user:
            raise HTTPException(404, "Not found")
        user["active"] = True
        return users, None

    _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/delete/{user_id}")
async def admin_delete(user_id: str, request: Request):
    ctx = _require_admin(request)
    user_id = _validate_safe_id(user_id, "user_id")
    if user_id == ctx.user_id:
        raise HTTPException(400, "Cannot delete yourself.")
    users = _read_users()
    user = next((u for u in users if u["id"] == user_id), None)
    if not user or user.get("active", True):
        raise HTTPException(400, "Deactivate before deleting.")
    if _GCS_BUCKET:
        bucket = _gcs_client().bucket(_GCS_BUCKET)
        for blob in list(bucket.list_blobs(prefix=f"{user_id}/")):
            blob.delete()
    else:
        root = DATA_DIR.resolve()
        d = (DATA_DIR / user_id).resolve()
        if not d.is_relative_to(root):
            raise HTTPException(400, "Invalid user_id.")
        if d.exists():
            shutil.rmtree(d)

    def _mut(cur_users):
        return [u for u in cur_users if u["id"] != user_id], None

    _mutate_json(DATA_DIR / "users.json", _mut, default_factory=list, blob_name="users.json")
    _revoke_reset_tokens_for_user(user_id)
    return RedirectResponse("/admin", status_code=303)


# ── Fleet APIs ───────────────────────────────────────────────────
def _fleet_report_data(from_date: str, to_date: str) -> dict:
    drivers = [u for u in _read_users() if u.get("role", "driver") == "driver" and u.get("active", True)]
    result = []
    summary = {"count": 0, "meter_total": 0.0, "tip_total": 0.0, "grand_total": 0.0,
               "owed_driver": 0.0, "expense_total": 0.0, "driver_earnings": 0.0}
    for u in drivers:
        prof = _read_profile(u["id"])
        pickups = _read(PICKUPS_F, u["id"])
        exps = _read(EXPENSES_F, u["id"])
        if from_date:
            pickups = [p for p in pickups if p.get("pickup_date", "") >= from_date]
            exps = [e for e in exps if e.get("date", "") >= from_date]
        if to_date:
            pickups = [p for p in pickups if p.get("pickup_date", "") <= to_date]
            exps = [e for e in exps if e.get("date", "") <= to_date]
        if not pickups and not exps:
            continue
        t = period_totals(pickups, prof, exps)
        m_tot = round(t["meter_cash"] + t["meter_credit"] + t["meter_voucher"], 2)
        tip_tot = round(t["tip_cash"] + t["tip_credit"] + t["tip_voucher"], 2)
        row = {"driver_id": u["id"], "driver_name": prof.get("driver_name", "") if prof else u["username"],
               "days_worked": len(set(p.get("pickup_date", "") for p in pickups)), "count": t["count"],
               "meter_total": m_tot, "tip_total": tip_tot, "grand_total": round(t["grand_total"], 2),
               "owed_driver": t["owed_driver"], "expense_total": t["expense_total"],
               "driver_earnings": t["driver_earnings"]}
        result.append(row)
        for k in ("count", "grand_total", "owed_driver", "expense_total", "meter_total", "tip_total", "driver_earnings"):
            summary[k] += row[k]
    summary = {k: round(v, 2) if isinstance(v, float) else v for k, v in summary.items()}
    summary["driver_count"] = len(result)
    return {"drivers": result, "summary": summary}


@app.get("/api/admin/fleet-report")
async def fleet_report_json(request: Request, from_date: str = "", to_date: str = ""):
    _require_admin(request)
    return _fleet_report_data(from_date, to_date)


@app.get("/api/admin/fleet-report-pdf")
async def fleet_report_pdf(request: Request, from_date: str = "", to_date: str = ""):
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, Table, TableStyle
    _require_admin(request)
    data = _fleet_report_data(from_date, to_date)
    buf = io.BytesIO()
    doc = _pdf_doc(buf, 0.75)
    styles = getSampleStyleSheet()
    period_lbl = _xml_escape(f"{from_date or 'all'} to {to_date or 'all'}")
    story = [Paragraph(f"TaxiLog Fleet Report ({period_lbl})", styles["Heading1"])]
    rows = [["Driver", "Days", "Trips", "Meter", "Tips", "Gross", "Expenses", "Owed", "Earnings"]] + [
        [d["driver_name"], str(d["days_worked"]), str(d["count"]), f"${d['meter_total']:.2f}",
         f"${d['tip_total']:.2f}", f"${d['grand_total']:.2f}", f"${d['expense_total']:.2f}",
         f"${d['owed_driver']:.2f}", f"${d['driver_earnings']:.2f}"]
        for d in data["drivers"]
    ]
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1C1C1A")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
    ]
    if data["drivers"]:
        s = data["summary"]
        rows.append([
            "Fleet Total", str(s["driver_count"]), str(s["count"]), f"${s['meter_total']:.2f}",
            f"${s['tip_total']:.2f}", f"${s['grand_total']:.2f}", f"${s['expense_total']:.2f}",
            f"${s['owed_driver']:.2f}", f"${s['driver_earnings']:.2f}",
        ])
        style_cmds.extend([
            ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#FDF8E6")),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("LINEABOVE", (0, -1), (-1, -1), 1.2, colors.HexColor("#D49B00")),
        ])
    tbl = Table(rows, colWidths=[1.3*inch, 0.5*inch, 0.55*inch, 0.8*inch, 0.75*inch, 0.8*inch, 0.8*inch, 0.8*inch, 0.8*inch])
    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)
    doc.build(story)
    return _pdf_response(buf, f"fleet_report_{from_date or 'all'}_to_{to_date or 'all'}.pdf")


@app.post("/api/admin/delete-all")
async def admin_delete_all(request: Request):
    _require_admin(request)
    users = _read_users()
    drivers = [u for u in users if u.get("role", "driver") != "admin"]
    admins  = [u for u in users if u.get("role", "driver") == "admin"]
    if _GCS_BUCKET:
        bucket = _gcs_client().bucket(_GCS_BUCKET)
        for u in drivers:
            for blob in list(bucket.list_blobs(prefix=f"{u['id']}/")):
                blob.delete()
    else:
        for u in drivers:
            d = DATA_DIR / u["id"]
            if d.exists():
                shutil.rmtree(d)
    _write_users(admins)
    return {"ok": True, "deleted_drivers": len(drivers)}


@app.get("/api/admin/backup/all")
async def admin_backup_all(request: Request):
    _require_admin(request)
    users = _read_users()
    buf = io.BytesIO()
    with zf_mod.ZipFile(buf, "w", zf_mod.ZIP_DEFLATED) as zf:
        zf.writestr("users.json", json.dumps(users, indent=2, default=str))
        for u in users:
            did = u["id"]
            for path, name, is_prof in [(PICKUPS_F, "pickups.json", False), (CUSTOMERS_F, "customers.json", False),
                                        (EXPENSES_F, "expenses.json", False), (SHIFTS_F, "shifts.json", False),
                                        (PROFILE_F, "profile.json", True)]:
                data = _read_profile(did) if is_prof else _read(path, did)
                zf.writestr(f"{did}/{name}", json.dumps(data or ({} if is_prof else []), indent=2, default=str))
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": f"attachment; filename=taxilog_fleet_backup_{date.today().isoformat()}.zip"})


@app.post("/api/admin/restore/all")
async def admin_restore_all(request: Request, file: UploadFile = File(...)):
    _require_admin(request)
    file_map = {"pickups.json": (PICKUPS_F, True), "customers.json": (CUSTOMERS_F, True),
                "expenses.json": (EXPENSES_F, True), "shifts.json": (SHIFTS_F, True),
                "profile.json": (PROFILE_F, False)}
    raw = await _read_upload_bounded(file, _MAX_ZIP_UPLOAD_BYTES)
    try:
        with zf_mod.ZipFile(io.BytesIO(raw)) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise HTTPException(400, "Backup ZIP contains too many entries.")
            remaining = _MAX_ZIP_UNCOMPRESSED
            restored = []
            by_name = {info.filename: info for info in infos}
            if "users.json" in by_name:
                raw_users = _read_zip_entry_bounded(zf, by_name["users.json"], remaining)
                remaining -= len(raw_users)
                users = json.loads(raw_users.decode("utf-8"))
                if not isinstance(users, list):
                    raise HTTPException(400, "users.json must be an array")
                for u in users:
                    if not isinstance(u, dict) or not u.get("id"):
                        raise HTTPException(400, "users.json contains invalid user record")
                    _validate_safe_id(str(u["id"]), "user_id")
                _write_users(users)
                restored.append("users.json")
            for info in infos:
                if info.is_dir() or info.filename == "users.json":
                    continue
                entry = info.filename
                if "\\" in entry or entry.startswith("/") or ".." in entry.split("/"):
                    raise HTTPException(400, f"Invalid path in backup ZIP: {entry}")
                parts = entry.split("/")
                if len(parts) != 2 or parts[1] not in file_map:
                    continue
                driver_id = _validate_safe_id(parts[0], "driver_id")
                path, expect_list = file_map[parts[1]]
                raw_entry = _read_zip_entry_bounded(zf, info, remaining)
                remaining -= len(raw_entry)
                parsed = json.loads(raw_entry.decode("utf-8"))
                if expect_list and not isinstance(parsed, list):
                    raise HTTPException(400, f"{entry}: expected array")
                if not expect_list and not isinstance(parsed, dict):
                    raise HTTPException(400, f"{entry}: expected object")
                _write(path, parsed, driver_id)
                restored.append(entry)
    except HTTPException:
        raise
    except (zf_mod.BadZipFile, json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid backup ZIP")
    return {"ok": True, "restored": restored}


# ── Pages ────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    ctx = _get_auth_ctx(request)
    if not ctx:
        return RedirectResponse("/login", status_code=303)
    if ctx.role == "admin" and not ctx.is_impersonating:
        return RedirectResponse("/admin", status_code=303)
    profile = _read_profile(ctx.effective_id)
    if not profile:
        return RedirectResponse("/setup", status_code=303)
    return _tmpl("index.html", request, {
        "profile": profile, "today": date.today().isoformat(),
        "google_maps_key": _GOOGLE_MAPS_KEY, "ask_enabled": _is_ai_enabled(), **_ctx_tmpl(ctx)
    })


@app.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    ctx = _get_auth_ctx(request)
    if not ctx:
        return RedirectResponse("/login", status_code=303)
    if ctx.is_impersonating:
        return RedirectResponse("/", status_code=303)
    prof = _read_profile(ctx.effective_id)
    return _tmpl("setup.html", request, {
        "profile": prof,
        "pay_history": _normalized_pay_history(prof),
        **_ctx_tmpl(ctx),
    })


@app.post("/setup")
async def save_profile(request: Request, driver_name: str = Form(...), vehicle: str = Form(""),
                       phone: str = Form(""), pay_mode: str = Form("standard"),
                       gate_fee: str = Form(""), company_pct: str = Form(""),
                       places: str = Form(""), effective_date: str = Form("")):
    ctx = _get_auth_ctx(request)
    if not ctx:
        return RedirectResponse("/login", status_code=303)
    if ctx.is_impersonating:
        return RedirectResponse("/", status_code=303)
    mode = (pay_mode or "standard").strip().lower()
    if mode not in _VALID_PAY_MODES:
        raise HTTPException(400, f"Invalid pay_mode: '{pay_mode}'.")
    parsed_gate = _money(gate_fee.strip(), field_name="gate_fee") if gate_fee.strip() else None
    parsed_pct = None
    if company_pct.strip():
        parsed_pct = _money(company_pct.strip(), field_name="company_pct")
        if parsed_pct > 100:
            raise HTTPException(400, "Invalid company_pct: must be between 0 and 100.")
    eff = effective_date.strip()
    if eff:
        try:
            date.fromisoformat(eff)
        except ValueError:
            raise HTTPException(400, "Invalid effective_date: expected YYYY-MM-DD.")
    else:
        eff = date.today().isoformat()

    existing = _read_profile(ctx.effective_id) or {}
    new_pay = _extract_pay_settings({"pay_mode": mode, "gate_fee": parsed_gate, "company_pct": parsed_pct})
    hist = _normalized_pay_history(existing)

    if not existing:
        hist = [{"effective_date": _BASELINE_EFFECTIVE_DATE, **new_pay}]
    else:
        cur_pay = _extract_pay_settings(hist[-1] if hist else existing)
        if new_pay != cur_pay:
            has_pickups = bool(_read(PICKUPS_F, ctx.effective_id))
            if not hist:
                if has_pickups:
                    hist = [
                        {"effective_date": _BASELINE_EFFECTIVE_DATE, **cur_pay},
                        {"effective_date": eff, **new_pay},
                    ]
                else:
                    hist = [{"effective_date": _BASELINE_EFFECTIVE_DATE, **new_pay}]
            elif not has_pickups and len(hist) == 1 and hist[0]["effective_date"] == _BASELINE_EFFECTIVE_DATE:
                hist = [{"effective_date": _BASELINE_EFFECTIVE_DATE, **new_pay}]
            else:
                by_date = {h["effective_date"]: h for h in hist}
                by_date[eff] = {"effective_date": eff, **new_pay}
                hist = [by_date[d] for d in sorted(by_date)]

    latest = _extract_pay_settings(hist[-1]) if hist else new_pay
    profile_doc = {
        "driver_name": driver_name.strip(), "vehicle": vehicle.strip(), "phone": phone.strip(),
        "pay_mode": latest["pay_mode"], "gate_fee": latest["gate_fee"], "company_pct": latest["company_pct"],
        "places": places.strip(),
    }
    if hist:
        profile_doc["pay_history"] = hist
    _write(PROFILE_F, profile_doc, ctx.effective_id)
    return RedirectResponse("/", status_code=303)


@app.post("/setup/pay-history/delete")
async def delete_pay_history_entry(request: Request, effective_date: str = Form(...)):
    ctx = _get_auth_ctx(request)
    if not ctx:
        return RedirectResponse("/login", status_code=303)
    if ctx.is_impersonating:
        return RedirectResponse("/", status_code=303)
    eff = effective_date.strip()
    existing = _read_profile(ctx.effective_id) or {}
    hist = _normalized_pay_history(existing)
    if len(hist) > 1:
        remaining = [h for h in hist if h["effective_date"] != eff]
        if remaining and len(remaining) != len(hist):
            latest = _extract_pay_settings(remaining[-1])
            existing["pay_history"] = remaining
            existing["pay_mode"] = latest["pay_mode"]
            existing["gate_fee"] = latest["gate_fee"]
            existing["company_pct"] = latest["company_pct"]
            _write(PROFILE_F, existing, ctx.effective_id)
    return RedirectResponse("/setup", status_code=303)


@app.get("/debrief", response_class=HTMLResponse)
async def debrief_page(request: Request):
    ctx = _get_auth_ctx(request)
    if not ctx:
        return RedirectResponse("/login", status_code=303)
    return _tmpl("debrief.html", request, {
        "profile": _read_profile(ctx.effective_id), "ask_enabled": _is_ai_enabled(),
        "today": date.today().isoformat(), **_ctx_tmpl(ctx)
    })


# ── Pickups CRUD + Quick Entry ───────────────────────────────────
_PICKUP_FIELDS = ("pickup_date", "pickup_time", "street_address", "city",
                  "customer_name", "phone_number", "destination_address",
                  "meter_total", "payment_method", "tip", "tip_payment_method",
                  "tip2", "tip2_payment_method")


def _trim(v):
    return v.strip() if isinstance(v, str) else v


@app.get("/api/pickups")
async def get_pickups(request: Request, date: Optional[str] = None):
    pickups = _read(PICKUPS_F, _auth(request))
    if date:
        pickups = [p for p in pickups if p.get("pickup_date") == date]
    return sorted(pickups, key=lambda p: p.get("pickup_time", ""))


@app.post("/api/pickups")
async def create_pickup(request: Request):
    did = _auth_write(request)
    body = await _json_body(request)
    rec = {"id": str(uuid.uuid4())}
    for k in _PICKUP_FIELDS:
        rec[k] = _trim(body.get(k, ""))
    rec["meter_total"] = _money(rec["meter_total"], field_name="meter_total")
    rec["tip"] = _money(rec["tip"], field_name="tip")
    rec["tip2"] = _money(rec["tip2"], field_name="tip2")
    rec["calculated_total"] = calc_total(rec["meter_total"], rec["tip"], rec["tip2"])
    rec["created_at"] = _utc_now()

    def _mut(pickups):
        if not isinstance(pickups, list):
            pickups = []
        pickups.append(rec)
        return pickups, rec

    _mutate_json(PICKUPS_F, _mut, driver_id=did, default_factory=list)
    upsert_customer(rec["customer_name"], rec["street_address"], rec["city"], rec["phone_number"], did)
    return rec


@app.get("/api/pickups/{pid}")
async def get_pickup(pid: str, request: Request):
    rec = next((p for p in _read(PICKUPS_F, _auth(request)) if p["id"] == pid), None)
    if not rec:
        raise HTTPException(404, "Not found")
    return rec


@app.put("/api/pickups/{pid}")
async def update_pickup(pid: str, request: Request):
    did = _auth_write(request)
    body = await _json_body(request)
    # Pre-validate numeric fields before acquiring write mutation
    if "meter_total" in body:
        _money(body["meter_total"], field_name="meter_total")
    if "tip" in body:
        _money(body["tip"], field_name="tip")
    if "tip2" in body:
        _money(body["tip2"], field_name="tip2")

    def _mut(pickups):
        idx = next((i for i, p in enumerate(pickups) if p.get("id") == pid), None)
        if idx is None:
            raise HTTPException(404, "Not found")
        rec = dict(pickups[idx])
        for k in _PICKUP_FIELDS:
            if k in body:
                rec[k] = _trim(body[k])
        rec["meter_total"] = _money(rec.get("meter_total"), field_name="meter_total")
        rec["tip"] = _money(rec.get("tip"), field_name="tip")
        rec["tip2"] = _money(rec.get("tip2"), field_name="tip2")
        rec["calculated_total"] = calc_total(rec["meter_total"], rec["tip"], rec["tip2"])
        pickups[idx] = rec
        return pickups, rec

    rec = _mutate_json(PICKUPS_F, _mut, driver_id=did, default_factory=list)
    upsert_customer(rec["customer_name"], rec["street_address"], rec["city"], rec["phone_number"], did)
    return rec


@app.delete("/api/pickups/{pid}")
async def delete_pickup(pid: str, request: Request):
    did = _auth_write(request)

    def _mut(pickups):
        if not any(p.get("id") == pid for p in pickups):
            raise HTTPException(404, "Not found")
        return [p for p in pickups if p.get("id") != pid], None

    _mutate_json(PICKUPS_F, _mut, driver_id=did, default_factory=list)
    return {"ok": True}


@app.delete("/api/pickups")
async def delete_all_pickups(request: Request):
    did = _auth_write(request)
    _write(PICKUPS_F, [], did)
    _write(CUSTOMERS_F, [], did)
    return {"ok": True}


_PARSE_SCHEMA = {
    "type": "object",
    "properties": {f: {"type": "string"} for f in _PICKUP_FIELDS},
    "required": list(_PICKUP_FIELDS),
    "additionalProperties": False,
}


@app.post("/api/parse-pickup")
async def parse_pickup(request: Request):
    did = _auth_write(request)
    body = await _json_body(request)
    text = str(body.get("text") or "").strip()
    if not text:
        return {"error": "Type or dictate the call first."}
    profile = _read_profile(did) or {}
    places = str(profile.get("places") or "").strip()
    system = (f"Extract one taxi pickup from a dispatch note. Local date: {body.get('local_date','')}, "
              f"local time: {body.get('local_time','')}. Return '' for any unstated field. "
              f"pickup_time must be 24h HH:MM. payment_method must be Cash, Credit, or Voucher.\n"
              + (f"Driver shorthand:\n{places}\n" if places else ""))
    try:
        raw = ask_ai(system, text, max_tokens=1024, task="quick_entry", output_schema=_PARSE_SCHEMA, effort="low")
        clean_raw = raw.strip()
        if clean_raw.startswith("```json"):
            clean_raw = clean_raw[7:]
        elif clean_raw.startswith("```"):
            clean_raw = clean_raw[3:]
        if clean_raw.endswith("```"):
            clean_raw = clean_raw[:-3]
        data = json.loads(clean_raw.strip())
    except (AIError, ValueError, TypeError) as e:
        return {"error": str(e)}
    fields = {k: str(data.get(k) or "").strip() for k in _PICKUP_FIELDS}
    if not any(fields.values()):
        return {"error": "No pickup details found."}
    return {"fields": fields}


# ── Expenses & Shifts ────────────────────────────────────────────
@app.get("/api/expenses")
async def get_expenses(request: Request, date: Optional[str] = None):
    exps = _read(EXPENSES_F, _auth(request))
    if date:
        exps = [e for e in exps if e.get("date") == date]
    return sorted(exps, key=lambda e: e.get("date", ""))


@app.post("/api/expenses")
async def create_expense(request: Request):
    did = _auth_write(request)
    body = await _json_body(request)
    rec = {"id": str(uuid.uuid4()), "date": _trim(body.get("date", "")),
           "category": _trim(body.get("category", "")),
           "amount": _money(body.get("amount"), field_name="amount"),
           "notes": _trim(body.get("notes", "")),
           "created_at": _utc_now()}

    def _mut(exps):
        if not isinstance(exps, list):
            exps = []
        exps.append(rec)
        return exps, rec

    return _mutate_json(EXPENSES_F, _mut, driver_id=did, default_factory=list)


@app.delete("/api/expenses/{eid}")
async def delete_expense(eid: str, request: Request):
    did = _auth_write(request)

    def _mut(exps):
        if not any(e.get("id") == eid for e in exps):
            raise HTTPException(404, "Not found")
        return [e for e in exps if e.get("id") != eid], None

    _mutate_json(EXPENSES_F, _mut, driver_id=did, default_factory=list)
    return {"ok": True}


@app.get("/api/shifts")
async def get_shifts(request: Request, date: Optional[str] = None):
    shifts = _read(SHIFTS_F, _auth(request))
    if date:
        shifts = [s for s in shifts if s.get("date") == date]
    return shifts


@app.post("/api/shifts")
async def save_shift(request: Request):
    did = _auth_write(request)
    body = await _json_body(request)
    d = _trim(body.get("date", ""))
    os_val = _money(body.get("odometer_start"), field_name="odometer_start")
    oe_val = _money(body.get("odometer_end"), field_name="odometer_end")
    miles = round(max(oe_val - os_val, 0), 1)
    start_t = _trim(body.get("start_time", ""))
    end_t = _trim(body.get("end_time", ""))
    notes = _trim(body.get("notes", ""))

    def _mut(shifts):
        if not isinstance(shifts, list):
            shifts = []
        existing = next((s for s in shifts if s.get("date") == d), None)
        if existing:
            existing.update({"start_time": start_t, "end_time": end_t,
                             "odometer_start": os_val, "odometer_end": oe_val,
                             "miles": miles, "notes": notes})
            return shifts, existing
        rec = {"id": str(uuid.uuid4()), "date": d, "start_time": start_t,
               "end_time": end_t, "odometer_start": os_val, "odometer_end": oe_val,
               "miles": miles, "notes": notes, "created_at": _utc_now()}
        shifts.append(rec)
        return shifts, rec

    return _mutate_json(SHIFTS_F, _mut, driver_id=did, default_factory=list)


# ── Daily Totals, Reports, Exports, AI ───────────────────────────
@app.get("/api/daily-totals")
async def daily_totals_api(request: Request, date: Optional[str] = None):
    did = _auth(request)
    profile = _read_profile(did)
    pickups = _read(PICKUPS_F, did)
    exps = _read(EXPENSES_F, did)
    if date:
        pickups = [p for p in pickups if p.get("pickup_date") == date]
        exps = [e for e in exps if e.get("date") == date]
    return period_totals(pickups, profile, exps, as_of_date=date)


def _csv_safe(v):
    if isinstance(v, (int, float)):
        return v
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@app.get("/api/report")
async def report_api(request: Request, from_date: str = "", to_date: str = ""):
    did = _auth(request)
    profile = _read_profile(did)
    pickups = _read(PICKUPS_F, did)
    exps = _read(EXPENSES_F, did)
    shifts_list = [s for s in _read(SHIFTS_F, did) if isinstance(s, dict) and s.get("date")]
    if from_date:
        pickups = [p for p in pickups if p.get("pickup_date", "") >= from_date]
        exps = [e for e in exps if e.get("date", "") >= from_date]
        shifts_list = [s for s in shifts_list if s.get("date", "") >= from_date]
    if to_date:
        pickups = [p for p in pickups if p.get("pickup_date", "") <= to_date]
        exps = [e for e in exps if e.get("date", "") <= to_date]
        shifts_list = [s for s in shifts_list if s.get("date", "") <= to_date]
    pmap, emap = {}, {}
    for p in pickups:
        pmap.setdefault(p.get("pickup_date", ""), []).append(p)
    for e in exps:
        emap.setdefault(e.get("date", ""), []).append(e)
    shifts = {s["date"]: s for s in shifts_list}
    days = []
    for d in sorted(set(pmap) | set(emap) | set(shifts)):
        dp = sorted(pmap.get(d, []), key=lambda x: x.get("pickup_time", ""))
        de = emap.get(d, [])
        t = period_totals(dp, profile, de, as_of_date=d)
        days.append({"date": d, "pickups": dp, "expenses": de, "shift": shifts.get(d), "totals": t})
    summary = period_totals(pickups, profile, exps, as_of_date=to_date or None)
    summary["shift_summary"] = _summarize_shifts(shifts_list)
    return {"days": days, "summary": summary}


@app.get("/api/report/csv")
async def report_csv(request: Request, from_date: str = "", to_date: str = ""):
    did = _auth(request)
    profile = _read_profile(did)
    pickups = _read(PICKUPS_F, did)
    exps = [e for e in _read(EXPENSES_F, did) if isinstance(e, dict)]
    shifts = [s for s in _read(SHIFTS_F, did) if isinstance(s, dict)]
    if from_date:
        pickups = [p for p in pickups if p.get("pickup_date", "") >= from_date]
        exps = [e for e in exps if e.get("date", "") >= from_date]
        shifts = [s for s in shifts if s.get("date", "") >= from_date]
    if to_date:
        pickups = [p for p in pickups if p.get("pickup_date", "") <= to_date]
        exps = [e for e in exps if e.get("date", "") <= to_date]
        shifts = [s for s in shifts if s.get("date", "") <= to_date]

    buf = io.StringIO()
    w = csv.writer(buf)

    # Section 1: Pickups
    w.writerow(["Date", "Time", "Street Address", "City", "Customer", "Phone", "Destination",
                "Meter", "Payment", "Tip", "Tip Payment", "2nd Tip", "2nd Tip Payment", "Total"])
    for p in sorted(pickups, key=lambda x: (x.get("pickup_date", ""), x.get("pickup_time", ""))):
        w.writerow([
            _csv_safe(p.get("pickup_date", "")), _csv_safe(p.get("pickup_time", "")),
            _csv_safe(p.get("street_address", "")), _csv_safe(p.get("city", "")),
            _csv_safe(p.get("customer_name", "")), _csv_safe(p.get("phone_number", "")),
            _csv_safe(p.get("destination_address", "")), _safe_float(p.get("meter_total"), 0.0),
            _csv_safe(p.get("payment_method", "")), _safe_float(p.get("tip"), 0.0),
            _csv_safe(p.get("tip_payment_method", "")), _safe_float(p.get("tip2"), 0.0),
            _csv_safe(p.get("tip2_payment_method", "")), _safe_float(p.get("calculated_total"), 0.0),
        ])

    # Section 2: Expenses
    w.writerow([])
    w.writerow(["EXPENSES"])
    w.writerow(["Date", "Category", "Amount", "Notes"])
    for e in sorted(exps, key=lambda x: (x.get("date", ""), x.get("created_at", ""))):
        w.writerow([
            _csv_safe(e.get("date", "")), _csv_safe(e.get("category", "")),
            _safe_float(e.get("amount"), 0.0), _csv_safe(e.get("notes", "")),
        ])

    # Section 3: Shifts
    w.writerow([])
    w.writerow(["SHIFTS"])
    w.writerow(["Date", "Start Time", "End Time", "Hours", "Odometer Start", "Odometer End", "Miles", "Notes"])
    for s in sorted(shifts, key=lambda x: x.get("date", "")):
        w.writerow([
            _csv_safe(s.get("date", "")), _csv_safe(s.get("start_time", "")),
            _csv_safe(s.get("end_time", "")), _shift_hours(s),
            _safe_float(s.get("odometer_start"), 0.0), _safe_float(s.get("odometer_end"), 0.0),
            _safe_float(s.get("miles"), 0.0), _csv_safe(s.get("notes", "")),
        ])

    # Section 4: Period Summary
    summary = period_totals(pickups, profile, exps)
    shift_sum = _summarize_shifts(shifts)
    w.writerow([])
    w.writerow(["SUMMARY"])
    w.writerow(["Metric", "Value"])
    for metric, val in [
        ("Pay Mode", summary["pay_mode"]),
        ("Pickups", summary["count"]),
        ("Cash Meter", summary["meter_cash"]),
        ("Credit Meter", summary["meter_credit"]),
        ("Voucher Meter", summary["meter_voucher"]),
        ("Cash Tips", summary["tip_cash"]),
        ("Credit Tips", summary["tip_credit"]),
        ("Voucher Tips", summary["tip_voucher"]),
        ("Gross Fares", summary["grand_total"]),
        ("Total Expenses", summary["expense_total"]),
        ("Owed Driver", summary["owed_driver"]),
        ("Driver Earnings", summary["driver_earnings"]),
        ("Shift Hours", shift_sum["total_hours"]),
        ("Shift Miles", shift_sum["total_miles"]),
    ]:
        w.writerow([metric, _csv_safe(val)])

    fname = f"taxilog_{from_date or 'all'}_to_{to_date or 'all'}.csv"
    return StreamingResponse(io.BytesIO(buf.getvalue().encode("utf-8")), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={fname}"})


@app.get("/api/report-pdf")
async def report_pdf(request: Request, from_date: str = "", to_date: str = ""):
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle
    data = await report_api(request, from_date, to_date)
    profile = _read_profile(_auth(request))
    buf = io.BytesIO()
    doc = _pdf_doc(buf, 0.75)
    styles = getSampleStyleSheet()
    driver_lbl = _xml_escape(str(profile.get("driver_name") or "Driver"))
    period_lbl = _xml_escape(f"{from_date or 'all'} to {to_date or 'all'}")
    story = [
        Paragraph(f"TaxiLog Earnings Report — {driver_lbl}", styles["Heading1"]),
        Paragraph(f"Period: {period_lbl}", styles["BodyText"]),
        Spacer(1, 8),
    ]

    # Period Summary Table
    s = data["summary"]
    sh_sum = s.get("shift_summary") or {}
    sum_rows = [
        ["Pickups", "Cash", "Credit", "Voucher", "Gross", "Expenses", "Owed", "Earnings"],
        [
            str(s["count"]),
            f"${(s['meter_cash'] + s['tip_cash']):.2f}",
            f"${(s['meter_credit'] + s['tip_credit']):.2f}",
            f"${(s['meter_voucher'] + s['tip_voucher']):.2f}",
            f"${s['grand_total']:.2f}",
            f"${s['expense_total']:.2f}",
            f"${s['owed_driver']:.2f}",
            f"${s['driver_earnings']:.2f}",
        ],
    ]
    sum_tbl = Table(sum_rows, colWidths=[0.65*inch, 0.8*inch, 0.8*inch, 0.8*inch, 0.85*inch, 0.85*inch, 0.85*inch, 0.9*inch])
    sum_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1C1C1A")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#FDF8E6")),
        ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
    ]))
    story.append(sum_tbl)
    if sh_sum.get("total_hours") or sh_sum.get("total_miles"):
        story.append(Paragraph(
            f"Shifts: {sh_sum.get('shift_count', 0)} logged | "
            f"{sh_sum.get('total_hours', 0.0):.1f} hrs | {sh_sum.get('total_miles', 0.0):.1f} mi",
            styles["BodyText"],
        ))
    story.append(Spacer(1, 10))

    for day in data["days"]:
        t = day["totals"]
        day_lbl = _xml_escape(str(day["date"]))
        story.append(Paragraph(
            f"{day_lbl} — {t['count']} rides | Gross ${t['grand_total']:.2f} | "
            f"Expenses ${t['expense_total']:.2f} | Owed ${t['owed_driver']:.2f} | Earnings ${t['driver_earnings']:.2f}",
            styles["Heading3"],
        ))
        sh = day.get("shift")
        if sh and (sh.get("start_time") or sh.get("end_time") or _safe_float(sh.get("miles")) > 0):
            sh_parts = []
            if sh.get("start_time") or sh.get("end_time"):
                sh_parts.append(f"{sh.get('start_time') or '—'}–{sh.get('end_time') or '—'}")
                hrs = _shift_hours(sh)
                if hrs > 0:
                    sh_parts.append(f"{hrs:.1f} hrs")
            if _safe_float(sh.get("miles")) > 0:
                sh_parts.append(f"{_safe_float(sh.get('miles')):.1f} mi")
            if sh.get("notes"):
                sh_parts.append(str(sh["notes"]))
            story.append(Paragraph(f"Shift: {_xml_escape(' · '.join(sh_parts))}", styles["BodyText"]))

        if day["pickups"]:
            rows = [["Time", "From", "To", "Pay", "Meter", "Tip", "Total"]] + [
                [p.get("pickup_time", ""), p.get("street_address", "")[:22], p.get("destination_address", "")[:22],
                 p.get("payment_method", "—"), f"${_safe_float(p.get('meter_total')):.2f}",
                 f"${(_safe_float(p.get('tip')) + _safe_float(p.get('tip2'))):.2f}",
                 f"${_safe_float(p.get('calculated_total')):.2f}"]
                for p in day["pickups"]
            ]
            tbl = Table(rows, colWidths=[0.65*inch, 1.5*inch, 1.5*inch, 0.7*inch, 0.75*inch, 0.65*inch, 0.75*inch])
            tbl.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1C1C1A")),
                                     ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                                     ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 7.5)]))
            story.extend([tbl, Spacer(1, 4)])

        if day["expenses"]:
            exp_rows = [["Expense Category", "Notes", "Amount"]] + [
                [str(e.get("category") or "Other"), str(e.get("notes") or "—")[:48],
                 f"-${_safe_float(e.get('amount')):.2f}"]
                for e in day["expenses"]
            ]
            exp_tbl = Table(exp_rows, colWidths=[1.6*inch, 4.1*inch, 0.8*inch])
            exp_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#FEF2F2")),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#B91C1C")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#FECACA")),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ]))
            story.extend([exp_tbl, Spacer(1, 4)])

        story.append(Spacer(1, 6))
    doc.build(story)
    return _pdf_response(buf, f"earnings_report_{from_date or 'all'}_to_{to_date or 'all'}.pdf")


@app.post("/api/ask")
async def ask_api(request: Request):
    did = _auth(request)
    if not _is_ai_enabled():
        raise HTTPException(503, "AI analysis not configured or disabled.")
    body = await _json_body(request)
    q = str(body.get("question", "")).strip()
    if not q:
        raise HTTPException(400, "No question provided.")
    from_d, to_d = str(body.get("from_date", "")), str(body.get("to_date", ""))
    profile = _read_profile(did) or {}
    pickups = sorted(
        [p for p in _read(PICKUPS_F, did)
         if (not from_d or p.get("pickup_date", "") >= from_d) and (not to_d or p.get("pickup_date", "") <= to_d)],
        key=lambda p: (p.get("pickup_date", ""), p.get("pickup_time", "")),
    )
    exps = sorted(
        [e for e in _read(EXPENSES_F, did)
         if isinstance(e, dict) and (not from_d or e.get("date", "") >= from_d) and (not to_d or e.get("date", "") <= to_d)],
        key=lambda e: e.get("date", ""),
    )
    shifts = sorted(
        [s for s in _read(SHIFTS_F, did)
         if isinstance(s, dict) and (not from_d or s.get("date", "") >= from_d) and (not to_d or s.get("date", "") <= to_d)],
        key=lambda s: s.get("date", ""),
    )
    totals = period_totals(pickups, profile, exps)
    shift_summary = _summarize_shifts(shifts)
    trunc_note = f" (showing latest 200 of {len(pickups)})" if len(pickups) > 200 else ""
    system = (f"You are a data analyst for a taxi driver. Pre-verified totals: {json.dumps(totals)}. "
              f"Shift summary: {json.dumps(shift_summary)}. "
              f"Pickups ({len(pickups)}{trunc_note}): {json.dumps(pickups[-200:])}. "
              f"Expenses ({len(exps)}): {json.dumps(exps[-100:])}. "
              f"Shifts ({len(shifts)}): {json.dumps(shifts[-100:])}. Be concise and exact.")
    try:
        return {"answer": ask_ai(system, q, max_tokens=4096, task="ask")}
    except AIError as e:
        return {"error": str(e)}


def _parse_local_date(local_date: str) -> date:
    if local_date:
        try:
            return date.fromisoformat(local_date.strip())
        except ValueError:
            pass
    return date.today()


@app.get("/api/debrief")
async def debrief_api(request: Request, period: str = "day", start: str = "", end: str = "",
                      force: int = 0, local_date: str = ""):
    ctx = _get_auth_ctx(request)
    if not ctx:
        raise HTTPException(401, "Not authenticated")
    if not _is_ai_enabled():
        raise HTTPException(503, "AI analysis not configured or disabled.")
    today = _parse_local_date(local_date)
    if period == "day":
        s, e = today.isoformat(), today.isoformat()
    elif period == "week":
        s, e = (today - timedelta(days=today.weekday())).isoformat(), today.isoformat()
    elif period == "month":
        s, e = today.replace(day=1).isoformat(), today.isoformat()
    else:
        s, e = start or today.isoformat(), end or today.isoformat()
    did = ctx.effective_id
    pickups = [p for p in _read(PICKUPS_F, did) if s <= p.get("pickup_date", "") <= e]
    if not pickups:
        return {"empty": True, "start": s, "end": e, "message": f"No pickups between {s} and {e}."}
    exps = [x for x in _read(EXPENSES_F, did) if isinstance(x, dict) and s <= x.get("date", "") <= e]
    shifts = [x for x in _read(SHIFTS_F, did) if isinstance(x, dict) and s <= x.get("date", "") <= e]
    profile = _read_profile(did) or {}
    active_model = _get_active_model_name("debrief")
    pickup_dates = sorted({p.get("pickup_date", "") for p in pickups})
    pay_sig = {d: _pay_settings_for_date(profile, d) for d in pickup_dates}
    cache_key = f"{period}:{s}:{e}"
    phash = hashlib.sha256(json.dumps({
        "pickups": pickups, "expenses": exps, "shifts": shifts,
        "pay": pay_sig, "model": active_model,
    }, sort_keys=True, default=str).encode()).hexdigest()
    debriefs = _read(DEBRIEFS_F, did)
    if not isinstance(debriefs, dict):
        debriefs = {}
    if not force and cache_key in debriefs and debriefs[cache_key].get("pickups_hash") == phash:
        ent = debriefs[cache_key]
        return {"debrief": ent["text"], "model": ent.get("model", active_model),
                "generated_at": ent["generated_at"], "cached": True, "start": s, "end": e}
    if ctx.is_impersonating:
        raise HTTPException(403, "Read-only")
    stats = period_totals(pickups, profile, exps)
    shift_summary = _summarize_shifts(shifts)
    try:
        text = ask_ai("Analyze this taxi driver's shift concisely under 350 words using the exact stats.",
                      f"Period {s} to {e}. Totals: {json.dumps(stats)}. Shifts: {json.dumps(shift_summary)}.",
                      max_tokens=1200, task="debrief")
    except AIError as err:
        return {"error": str(err), "start": s, "end": e}
    gen_at = _utc_now()
    entry = {"text": text, "model": active_model, "generated_at": gen_at, "pickups_hash": phash}

    def _mut(cur):
        if not isinstance(cur, dict):
            cur = {}
        cur[cache_key] = entry
        return cur, None

    _mutate_json(DEBRIEFS_F, _mut, driver_id=did, default_factory=dict)
    return {"debrief": text, "model": active_model, "generated_at": gen_at, "cached": False, "start": s, "end": e}


# ── Customers ────────────────────────────────────────────────────
@app.get("/api/customers/suggest")
async def suggest_customers(request: Request, q: str = ""):
    if len(q) < 2:
        return []
    ql = q.lower()
    return [c for c in _read(CUSTOMERS_F, _auth(request))
            if ql in c.get("name", "").lower() or ql in c.get("street_address", "").lower() or ql in c.get("phone", "").lower()][:10]


@app.get("/api/customers/lookup")
async def lookup_customer(request: Request, phone: str = "", address: str = ""):
    custs = _read(CUSTOMERS_F, _auth(request))
    if phone:
        c = next((x for x in custs if x.get("phone") == phone), None)
        if c:
            return c
    if address:
        c = next((x for x in custs if x.get("street_address", "").lower() == address.lower()), None)
        if c:
            return c
    return {}


# ── Driver Backup & Restore (100% v1 Production Compatible) ──────
_BACKUP_FILES = {
    "pickups":   (PICKUPS_F,   True),
    "customers": (CUSTOMERS_F, True),
    "expenses":  (EXPENSES_F,  True),
    "shifts":    (SHIFTS_F,    True),
    "profile":   (PROFILE_F,   False),
}


@app.get("/api/backup/all")
async def backup_all(request: Request):
    did = _auth(request)
    buf = io.BytesIO()
    with zf_mod.ZipFile(buf, "w", zf_mod.ZIP_DEFLATED) as zf:
        for name, (path, _) in _BACKUP_FILES.items():
            data = (_read_profile(did) or {}) if name == "profile" else (_read(path, did) or [])
            zf.writestr(f"{name}.json", json.dumps(data, indent=2, default=str))
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": f"attachment; filename=taxilog_backup_{date.today().isoformat()}.zip"})


@app.post("/api/restore/all")
async def restore_all(request: Request, file: UploadFile = File(...)):
    did = _auth_write(request)
    raw = await _read_upload_bounded(file, _MAX_ZIP_UPLOAD_BYTES)
    try:
        with zf_mod.ZipFile(io.BytesIO(raw)) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise HTTPException(400, "Backup ZIP contains too many entries.")
            by_name = {info.filename: info for info in infos}
            remaining = _MAX_ZIP_UNCOMPRESSED
            restored = []
            for name, (path, expect_list) in _BACKUP_FILES.items():
                fname = f"{name}.json"
                if fname in by_name:
                    raw_entry = _read_zip_entry_bounded(zf, by_name[fname], remaining)
                    remaining -= len(raw_entry)
                    parsed = json.loads(raw_entry.decode("utf-8"))
                    if expect_list and not isinstance(parsed, list):
                        raise HTTPException(400, f"{fname}: expected JSON array")
                    if not expect_list and not isinstance(parsed, dict):
                        raise HTTPException(400, f"{fname}: expected JSON object")
                    _write(path, parsed, did)
                    restored.append(fname)
    except HTTPException:
        raise
    except (zf_mod.BadZipFile, json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid backup ZIP")
    return {"ok": True, "restored": restored}


def _register_backup_pair(name: str, path: Path, expect_list: bool):
    async def _bkp(request: Request):
        did = _auth(request)
        data = _read_profile(did) if name == "profile" else _read(path, did)
        content = json.dumps(data, indent=2, default=str).encode()
        return StreamingResponse(io.BytesIO(content), media_type="application/json",
                                 headers={"Content-Disposition": f"attachment; filename={name}_{date.today().isoformat()}.json"})

    async def _rst(request: Request, file: UploadFile = File(...)):
        did = _auth_write(request)
        raw = await _read_upload_bounded(file, _MAX_JSON_UPLOAD_BYTES)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise HTTPException(400, "Invalid JSON file")
        if expect_list and not isinstance(data, list):
            raise HTTPException(400, "Expected JSON array")
        if not expect_list and not isinstance(data, dict):
            raise HTTPException(400, "Expected JSON object")
        _write(path, data, did)
        return {"ok": True}

    _bkp.__name__ = f"backup_{name}"
    _rst.__name__ = f"restore_{name}"
    app.get(f"/api/backup/{name}")(_bkp)
    app.post(f"/api/restore/{name}")(_rst)


for _n, (_p, _el) in _BACKUP_FILES.items():
    _register_backup_pair(_n, _p, _el)


# ── Entry Point ──────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=not _GCS_BUCKET)