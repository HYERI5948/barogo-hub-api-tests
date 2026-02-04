#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
API Test Runner with Newman + JUnit XML Generation
Python version - Converted from PowerShell
"""

import os
import sys
import json
import subprocess
import re
from datetime import datetime
from pathlib import Path
import requests
import argparse
from typing import Dict, List, Optional
import glob

# UTF-8 설정
if sys.platform == 'win32':
    import codecs
    sys.stdout = codecs.getwriter('utf-8')(sys.stdout.buffer, 'strict')
    sys.stderr = codecs.getwriter('utf-8')(sys.stderr.buffer, 'strict')

os.environ['PYTHONUTF8'] = '1'
os.environ['NODE_OPTIONS'] = '--no-deprecation'

# Configuration
DEFAULT_COLLECTION = r"../collections/[MASTER] 바로고 API (ZOO - Hub API).postman_collection.json"
DEFAULT_ENVIRONMENT = r"../environments/Barogo API (QC).postman_environment.json"

# Slack 설정 import
try:
    from config import SLACK_WEBHOOK_URL, SLACK_API_TOKEN, SLACK_CHANNEL, SLACK_UPLOAD_CHANNEL
except ImportError:
    # config.py가 없으면 환경변수에서 읽기
    SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL")
    SLACK_API_TOKEN = os.getenv("SLACK_API_TOKEN")
    SLACK_CHANNEL = "#rnd_qa_api_e2e_results"
    SLACK_UPLOAD_CHANNEL = "U05RHGR2GHW"

REPORT_DIR = "./reports"
MENTION_USER_ID = "U05RHGR2GHW"


class Colors:
    """콘솔 색상"""
    CYAN = '\033[96m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    GRAY = '\033[90m'
    DARK_GRAY = '\033[2m'
    DARK_RED = '\033[31m'
    DARK_CYAN = '\033[36m'
    MAGENTA = '\033[95m'
    WHITE = '\033[97m'
    RESET = '\033[0m'


def print_color(text: str, color: str = ''):
    """색상 출력"""
    print(f"{color}{text}{Colors.RESET}")


def get_collection_name(collection_path: str) -> str:
    """Collection 이름 추출"""
    try:
        with open(collection_path, 'r', encoding='utf-8') as f:
            collection_json = json.load(f)
            return collection_json['info']['name']
    except Exception as e:
        print_color(f"  Warning: Could not read collection JSON: {e}", Colors.YELLOW)
        return Path(collection_path).stem.replace('.postman_collection', '')


def send_slack_message(webhook_url: str, payload: dict) -> bool:
    """Slack 메시지 전송"""
    try:
        response = requests.post(
            webhook_url,
            json=payload,
            headers={'Content-Type': 'application/json; charset=utf-8'},
            timeout=10
        )
        return response.status_code == 200
    except Exception as e:
        print_color(f"  Slack send failed: {e}", Colors.YELLOW)
        return False


def upload_slack_file(file_path: str, bot_token: str, channel: str, title: str, comment: str) -> bool:
    """Slack 파일 업로드"""
    if not os.path.exists(file_path):
        print_color(f"  File not found: {file_path}", Colors.YELLOW)
        return False
    
    if not bot_token or bot_token == "xoxb-YOUR-BOT-TOKEN-HERE":
        print_color("  Skipping upload (Bot Token not configured)", Colors.YELLOW)
        return False
    
    try:
        with open(file_path, 'rb') as f:
            file_content = f.read()
        
        print_color(f"  File size: {len(file_content)} bytes", Colors.GRAY)
        print_color(f"  Target: {channel}", Colors.GRAY)
        
        files = {
            'file': (os.path.basename(file_path), file_content, 'text/html')
        }
        
        data = {
            'channels': channel,
            'title': title,
            'initial_comment': comment
        }
        
        response = requests.post(
            'https://slack.com/api/files.uploadV2',
            headers={'Authorization': f'Bearer {bot_token}'},
            data=data,
            files=files,
            timeout=30
        )
        
        result = response.json()
        
        if result.get('ok'):
            print_color("  File uploaded successfully!", Colors.GREEN)
            return True
        else:
            print_color(f"  Upload failed: {result.get('error')}", Colors.YELLOW)
            return False
            
    except Exception as e:
        print_color(f"  Upload error: {e}", Colors.YELLOW)
        return False


def get_request_path_by_id(items: list, target_id: str, parent_path: str = "") -> Optional[str]:
    """Collection에서 ID로 request 경로 찾기"""
    for item in items:
        current_path = f"{parent_path} / {item['name']}" if parent_path else item['name']
        
        if item.get('id') == target_id:
            return current_path
        
        if 'item' in item:
            found_path = get_request_path_by_id(item['item'], target_id, current_path)
            if found_path:
                return found_path
    
    return None


def get_request_paths(items: list, parent_path: str = "") -> Dict[str, str]:
    """모든 request 경로 매핑"""
    paths = {}
    for item in items:
        current_path = f"{parent_path} / {item['name']}" if parent_path else item['name']
        
        if 'item' in item:
            sub_paths = get_request_paths(item['item'], current_path)
            paths.update(sub_paths)
        else:
            paths[item['name']] = current_path
    
    return paths


def run_newman(collection_path: str, environment_path: str, report_dir: str, 
               collection_name: str, collection_json: dict) -> dict:
    """Newman 실행 및 결과 파싱"""
    
    # 리포트 디렉토리 생성
    os.makedirs(report_dir, exist_ok=True)
    
    # 타임스탬프
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    today_date = datetime.now().strftime("%Y%m%d")
    start_time = datetime.now()
    start_time_str = start_time.strftime("%H:%M:%S")
    start_date_str = start_time.strftime("%m/%d")
    
    # 오늘 실행 회차 계산
    today_reports = glob.glob(os.path.join(report_dir, f"*{today_date}*.html"))
    run_number = len(today_reports) + 1
    
    # 경로 설정
    report_path = os.path.join(report_dir, f"{collection_name}-{timestamp}.html")
    json_path = os.path.join(report_dir, f"result_{timestamp}.json")
    junit_path = os.path.join(report_dir, f"junit_{timestamp}.xml")
    log_path = os.path.join(report_dir, f"newman_log_{timestamp}.txt")
    
    # 헤더 출력
    os.system('cls' if os.name == 'nt' else 'clear')
    print()
    print("=" * 40)
    print_color(f"   {collection_name}", Colors.CYAN)
    print("=" * 40)
    print()
    print_color(f"Started: {start_time_str} | User: {os.getenv('USERNAME', 'user')} | Run #{run_number}", Colors.GRAY)
    print()
    
    # Slack 시작 알림
    print_color("Sending start notification to Slack...", Colors.YELLOW)
    start_blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f":hourglass_flowing_sand: API Test Running... #{run_number}", "emoji": True}},
        {"type": "divider"},
        {"type": "section", "fields": [
            {"type": "mrkdwn", "text": f"*:package: Collection*\n{collection_name}"},
            {"type": "mrkdwn", "text": f"*:hash: Run*\n#{run_number}"},
            {"type": "mrkdwn", "text": f"*:bust_in_silhouette: User*\n{os.getenv('USERNAME', 'user')}"},
            {"type": "mrkdwn", "text": f"*:clock3: Started*\n{start_date_str} {start_time_str}"}
        ]},
        {"type": "divider"},
        {"type": "section", "text": {"type": "mrkdwn", "text": "*:globe_with_meridians: Environment:* Barogo QC"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": ":arrows_counterclockwise: Test in progress... Results will be posted when complete."}]}
    ]
    
    if send_slack_message(SLACK_WEBHOOK_URL, {"blocks": start_blocks}):
        print_color("  Start notification sent!\n", Colors.GREEN)
    else:
        print_color("  Start notification failed\n", Colors.YELLOW)
    
    # Newman reporters 체크
    print_color("Checking reporters...", Colors.GRAY)
    has_htmlextra = False
    try:
        result = subprocess.run(['npm', 'list', '-g', 'newman-reporter-htmlextra'], 
                              capture_output=True, text=True, timeout=10)
        has_htmlextra = 'newman-reporter-htmlextra@' in result.stdout
    except:
        pass
    
    if has_htmlextra:
        print_color("  HTMLExtra OK", Colors.GREEN)
    else:
        print_color("  HTMLExtra Not installed (npm install -g newman-reporter-htmlextra)", Colors.YELLOW)
    print_color("  JUnit OK (built-in)", Colors.GREEN)
    print()
    
    # Newman 실행
    print_color("Running Newman...\n", Colors.YELLOW)
    print_color("Running with options\n  - Dark theme\n  - Show only failures\n  - Compact view\n  - JUnit XML generation\n", Colors.DARK_GRAY)
    
    reporters = "cli,json,junit"
    newman_args = [
            'node',
            r'C:\Users\harry5948\AppData\Roaming\npm\node_modules\newman\bin\newman.js',
            'run', collection_path,
            '-e', environment_path,
            '-r', reporters,
            '--reporter-json-export', json_path,
            '--reporter-junit-export', junit_path,
            '--timeout-request', '30000',
            '--color', 'auto'
        ]
    
    if has_htmlextra:
        newman_args[5] = 'cli,json,junit,htmlextra'
        newman_args.extend([
            '--reporter-htmlextra-export', report_path,
            '--reporter-htmlextra-darkTheme',
            '--reporter-htmlextra-showOnlyFails',
            '--reporter-htmlextra-skipSensitiveData',
            '--reporter-htmlextra-omitHeaders',
            '--reporter-htmlextra-browserTitle', f"{collection_name} Test Report"
        ])
    
    print_color("Executing Newman...\n", Colors.GRAY)
    
    newman_output = []
    cli_path_map = {}
    
    try:
        # Python을 unbuffered 모드로 
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        
        process = subprocess.Popen(
            newman_args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',  
            bufsize=1,
            env=env
        )

        with open(log_path, 'w', encoding='utf-8') as log_file:
            for line in iter(process.stdout.readline, ''):
                print(line, end='', flush=True)
                log_file.write(line)
                log_file.flush()
                newman_output.append(line)


                # CLI 경로 파싱
                match = re.search(r'inside (.+)', line)
                if match:
                    full_path = match.group(1)
                    path_parts = full_path.split(' / ')
                    if path_parts:
                        request_name = path_parts[-1]
                        if request_name not in cli_path_map:
                            cli_path_map[request_name] = full_path

        process.wait()
        exit_code = process.returncode
        
    except Exception as e:
        print_color(f"Newman execution failed: {e}", Colors.RED)
        exit_code = 1
        newman_output = [f"Execution error: {e}"]
    
    end_time = datetime.now()
    end_time_str = end_time.strftime("%H:%M:%S")
    duration = (end_time - start_time).total_seconds()
    
    # 결과 파싱
    print_color("\nParsing results...", Colors.GRAY)
    
    passed = failed = total = 0
    total_requests = 0
    failure_listing_items = []
    failure_number = 0
    iterations = test_scripts = prerequest_scripts = 0
    total_data_received = "0 MB"
    avg_response_time = min_response_time = max_response_time = "0ms"
    
    if duration >= 60:
        minutes = int(duration // 60)
        seconds = round(duration % 60, 0)
        total_run_duration = f"{minutes}m {seconds}s"
    else:
        total_run_duration = f"{round(duration, 1)}s"
    
    # JSON 결과 파싱
    if os.path.exists(json_path):
        print_color(f"  JSON file found: {json_path}", Colors.GRAY)
        try:
            with open(json_path, 'r', encoding='utf-8') as f:
                json_data = json.load(f)
            
            # 통계 추출
            if 'run' in json_data and 'stats' in json_data['run']:
                stats = json_data['run']['stats']
                iterations = stats.get('iterations', {}).get('total', 0)
                test_scripts = stats.get('testScripts', {}).get('total', 0)
                prerequest_scripts = stats.get('prerequestScripts', {}).get('total', 0)
                print_color(f"  Stats loaded: iterations={iterations}, testScripts={test_scripts}", Colors.GRAY)
            
            if 'run' in json_data and 'transfers' in json_data['run']:
                data_bytes = json_data['run']['transfers'].get('responseTotal', 0)
                data_mb = round(data_bytes / (1024 * 1024), 2)
                total_data_received = f"{data_mb} MB"
            
            if 'run' in json_data and 'timings' in json_data['run']:
                timings = json_data['run']['timings']
                avg_ms = round(timings.get('responseAverage', 0), 0)
                min_ms = round(timings.get('responseMin', 0), 0)
                max_ms = round(timings.get('responseMax', 0), 0)
                avg_response_time = f"{int(avg_ms)}ms"
                min_response_time = f"{int(min_ms)}ms"
                max_response_time = f"{int(max_ms)}ms"
            
            # Request 경로 매핑
            request_paths = {}
            try:
                if 'item' in collection_json:
                    request_paths = get_request_paths(collection_json['item'])
                    print_color(f"  Request paths mapped: {len(request_paths)} items", Colors.GREEN)
            except Exception as e:
                print_color(f"  Failed to map request paths: {e}", Colors.YELLOW)
            
            # Executions 파싱
            if 'run' in json_data and 'executions' in json_data['run']:
                executions = json_data['run']['executions']
                total_requests = len(executions)
                print_color(f"  Found {total_requests} requests", Colors.GRAY)
                
                for exec_data in executions:
                    request_name = exec_data['item']['name']
                    request_id = exec_data['item'].get('id')
                    request_failed = False
                    
                    # 경로 매핑 - 우선순위 변경!
                    full_path = request_name
                    
                    # 1순위: CLI 출력 (가장 정확함!)
                    if request_name in cli_path_map:
                        full_path = cli_path_map[request_name]
                    # 2순위: ID로 찾기
                    elif request_id and 'item' in collection_json:
                        found_path = get_request_path_by_id(collection_json['item'], request_id)
                        if found_path:
                            full_path = found_path
                    # 3순위: 사전 매핑
                    elif request_name in request_paths:
                        full_path = request_paths[request_name]
                    
                    # Request 에러 체크
                    if 'requestError' in exec_data and exec_data['requestError']:
                        request_failed = True
                        error_msg = exec_data['requestError'].get('message', '')
                        failure_number += 1
                        failure_listing_items.append({
                            'number': failure_number,
                            'errorType': exec_data['requestError'].get('name', 'Error'),
                            'assertionName': 'Request Error',
                            'errorMessage': error_msg,
                            'location': 'request',
                            'requestPath': full_path
                        })
                    
                    # Assertions 체크
                    if 'assertions' in exec_data:
                        assertion_index = 0
                        for assertion in exec_data['assertions']:
                            total += 1
                            if 'error' in assertion and assertion['error']:
                                failed += 1
                                request_failed = True
                                failure_number += 1
                                failure_listing_items.append({
                                    'number': failure_number,
                                    'errorType': assertion['error'].get('name', 'AssertionError'),
                                    'assertionName': assertion.get('assertion', ''),
                                    'errorMessage': assertion['error'].get('message', ''),
                                    'location': f"assertion:{assertion_index} in test-script",
                                    'requestPath': full_path
                                })
                            else:
                                passed += 1
                            assertion_index += 1
                
                print_color(f"  Parsed {total} assertions ({passed} passed, {failed} failed)", Colors.GRAY)
        
        except Exception as e:
            print_color(f"  JSON parse error: {e}", Colors.YELLOW)
    else:
        print_color(f"  No JSON report found at {json_path}", Colors.YELLOW)
    
    # Fallback
    if total == 0:
        total = max(total_requests, 1)
        if exit_code == 0:
            passed = total
        else:
            failed = total
    
    pass_rate = round((passed / total * 100), 2) if total > 0 else 0
    
    print_color(f"  DEBUG: passed={passed}, failed={failed}, total={total}", Colors.CYAN)
    
    # JUnit XML 확인
    print()
    print("=" * 40)
    print_color("JUnit XML Report", Colors.YELLOW)
    print("=" * 40)
    
    if os.path.exists(junit_path):
        print_color("\nJUnit XML generated successfully!", Colors.GREEN)
        print_color(f"   Location: {junit_path}", Colors.GRAY)
    else:
        print_color("\nJUnit XML file not found!", Colors.RED)
        print_color(f"   Expected: {junit_path}", Colors.GRAY)
    
    # 콘솔 출력
    print("\n" + "=" * 40 + "\n")
    if failed == 0:
        print_color("  ALL PASS", Colors.GREEN)
    else:
        print_color("  FAILED", Colors.RED)
    print_color(f"  {passed} / {total} | {pass_rate}% | {round(duration, 2)}s", Colors.GRAY)
    print_color(f"  Run #{run_number} | {start_time_str} - {end_time_str}\n", Colors.DARK_GRAY)
    
    # 실패 리스팅 출력
    if failure_listing_items:
        print_color("#  failure              detail\n", Colors.RED)
        for item in failure_listing_items:
            num_str = str(item['number']).rjust(2)
            error_type = item['errorType'].ljust(18)
            print_color(f" {num_str}.  {error_type} {item['assertionName']}", Colors.RED)
            
            if item['errorMessage']:
                msg = item['errorMessage'][:80] + "..." if len(item['errorMessage']) > 80 else item['errorMessage']
                print_color(f"                        {msg}", Colors.DARK_RED)
            print_color(f"                        at {item['location']}", Colors.DARK_GRAY)
            print_color(f"                        inside \"{item['requestPath']}\"", Colors.DARK_GRAY)
            print()
    
    return {
        'passed': passed,
        'failed': failed,
        'total': total,
        'pass_rate': pass_rate,
        'duration': duration,
        'total_run_duration': total_run_duration,
        'start_time_str': start_time_str,
        'end_time_str': end_time_str,
        'start_date_str': start_date_str,
        'run_number': run_number,
        'report_path': report_path,
        'junit_path': junit_path,
        'failure_listing_items': failure_listing_items,
        'iterations': iterations,
        'test_scripts': test_scripts,
        'prerequest_scripts': prerequest_scripts,
        'total_requests': total_requests,
        'total_data_received': total_data_received,
        'avg_response_time': avg_response_time,
        'min_response_time': min_response_time,
        'max_response_time': max_response_time,
        'exit_code': exit_code
    }

def generate_failure_html(results: dict, collection_name: str, report_dir: str) -> str:
    """실패 케이스만 모아서 HTML 리포트 생성"""
    
    if not results['failure_listing_items']:
        print_color("  No failures to report", Colors.GREEN)
        return None
    
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    # 에러 타입별 카운트
    error_types = {}
    for item in results['failure_listing_items']:
        error_type = item['errorType']
        error_types[error_type] = error_types.get(error_type, 0) + 1
    
    # 필터 버튼 생성
    filter_buttons = f'<button class="filter-btn active" onclick="filterByType(\'all\')">All ({results["failed"]})</button>\n'
    for error_type, count in error_types.items():
        filter_buttons += f'            <button class="filter-btn" onclick="filterByType(\'{error_type}\')">{error_type} ({count})</button>\n'
    
    # 실패 아이템 HTML 생성
    failure_items_html = ""
    for item in results['failure_listing_items']:
        failure_items_html += f'''
            <div class="failure-item" data-type="{item['errorType']}">
                <div class="failure-header">
                    <div class="failure-number">{item['number']}</div>
                    <div class="failure-title">
                        <strong>{item['assertionName']}</strong>
                        <br>
                        <span class="failure-type">{item['errorType']}</span>
                    </div>
                </div>
                <div class="failure-body">
                    <div class="error-message">{item['errorMessage']}</div>
                    <div class="location">
                        <strong>📍 Location:</strong><br>
                        {item['requestPath']}
                    </div>
                </div>
            </div>
'''
    
    html_content = f'''<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>API Test Failure Report</title>
    <style>
        * {{
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }}
        
        body {{
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            background: #1a1a1a;
            color: #e0e0e0;
            padding: 20px;
        }}
        
        .container {{
            max-width: 1400px;
            margin: 0 auto;
        }}
        
        .header {{
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            padding: 30px;
            border-radius: 10px;
            margin-bottom: 30px;
            box-shadow: 0 4px 6px rgba(0,0,0,0.3);
        }}
        
        .header h1 {{
            font-size: 28px;
            margin-bottom: 10px;
        }}
        
        .stats {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 15px;
            margin-bottom: 30px;
        }}
        
        .stat-card {{
            background: #2a2a2a;
            padding: 20px;
            border-radius: 8px;
            border-left: 4px solid #667eea;
        }}
        
        .stat-card h3 {{
            font-size: 14px;
            color: #999;
            margin-bottom: 8px;
        }}
        
        .stat-card .value {{
            font-size: 24px;
            font-weight: bold;
            color: #fff;
        }}
        
        .failure-item {{
            background: #2a2a2a;
            border-left: 4px solid #e74c3c;
            margin-bottom: 15px;
            border-radius: 8px;
            overflow: hidden;
            transition: transform 0.2s;
        }}
        
        .failure-item:hover {{
            transform: translateX(5px);
        }}
        
        .failure-header {{
            padding: 15px 20px;
            background: #333;
            cursor: pointer;
            display: flex;
            align-items: center;
            gap: 15px;
        }}
        
        .failure-number {{
            background: #e74c3c;
            color: white;
            width: 35px;
            height: 35px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-weight: bold;
            flex-shrink: 0;
        }}
        
        .failure-title {{
            flex: 1;
        }}
        
        .failure-type {{
            display: inline-block;
            background: #e67e22;
            color: white;
            padding: 4px 12px;
            border-radius: 12px;
            font-size: 12px;
            font-weight: bold;
        }}
        
        .failure-body {{
            padding: 20px;
            border-top: 1px solid #444;
        }}
        
        .error-message {{
            background: #1a1a1a;
            padding: 15px;
            border-radius: 6px;
            margin-bottom: 15px;
            font-family: 'Courier New', monospace;
            color: #ff6b6b;
            font-size: 14px;
        }}
        
        .location {{
            color: #888;
            font-size: 13px;
            margin-top: 10px;
        }}
        
        .location strong {{
            color: #aaa;
        }}
        
        .filter-buttons {{
            display: flex;
            gap: 10px;
            margin-bottom: 20px;
            flex-wrap: wrap;
        }}
        
        .filter-btn {{
            padding: 8px 16px;
            background: #2a2a2a;
            border: 2px solid #444;
            color: #e0e0e0;
            border-radius: 6px;
            cursor: pointer;
            transition: all 0.3s;
        }}
        
        .filter-btn:hover {{
            background: #3a3a3a;
            border-color: #667eea;
        }}
        
        .filter-btn.active {{
            background: #667eea;
            border-color: #667eea;
            color: white;
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>🔴 API Test Failure Report</h1>
            <p>{collection_name} - {timestamp}</p>
        </div>
        
        <div class="stats">
            <div class="stat-card">
                <h3>Total Tests</h3>
                <div class="value">{results['total']:,}</div>
            </div>
            <div class="stat-card">
                <h3>Passed</h3>
                <div class="value" style="color: #2ecc71;">{results['passed']:,}</div>
            </div>
            <div class="stat-card">
                <h3>Failed</h3>
                <div class="value" style="color: #e74c3c;">{results['failed']}</div>
            </div>
            <div class="stat-card">
                <h3>Pass Rate</h3>
                <div class="value">{results['pass_rate']}%</div>
            </div>
            <div class="stat-card">
                <h3>Duration</h3>
                <div class="value">{results['total_run_duration']}</div>
            </div>
        </div>
        
        <div class="filter-buttons">
            {filter_buttons}
        </div>
        
        <div id="failures">
{failure_items_html}
        </div>
    </div>
    
    <script>
        function filterByType(type) {{
            const items = document.querySelectorAll('.failure-item');
            const buttons = document.querySelectorAll('.filter-btn');
            
            buttons.forEach(btn => btn.classList.remove('active'));
            event.target.classList.add('active');
            
            items.forEach(item => {{
                if (type === 'all' || item.dataset.type === type) {{
                    item.style.display = 'block';
                }} else {{
                    item.style.display = 'none';
                }}
            }});
        }}
    </script>
</body>
</html>
'''
    
    # 파일 저장
    failure_report_path = os.path.join(report_dir, f"failure_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html")
    try:
        with open(failure_report_path, 'w', encoding='utf-8') as f:
            f.write(html_content)
        print_color(f"\n✅ Failure report: {failure_report_path}", Colors.GREEN)
        return failure_report_path
    except Exception as e:
        print_color(f"\n❌ Failed to generate failure report: {e}", Colors.RED)
        return None


def send_slack_results(results: dict, collection_name: str):
    """Slack 결과 알림 전송"""
    print_color("Sending to Slack...", Colors.YELLOW)
    
    status = "PASS" if results['failed'] == 0 else "FAIL"
    status_emoji = ":large_green_circle:" if results['failed'] == 0 else ":red_circle:"
    header_emoji = ":white_check_mark:" if results['failed'] == 0 else ":x:"
    
    blocks = []
    
    # 헤더
    blocks.append({"type": "header", "text": {"type": "plain_text", "text": f"{header_emoji} {status} - {collection_name} #{results['run_number']}", "emoji": True}})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"cc <@{MENTION_USER_ID}>"}]})
    blocks.append({"type": "divider"})
    
    # 결과 요약
    blocks.append({
        "type": "section",
        "fields": [
            {"type": "mrkdwn", "text": f"*Status*\n{status_emoji} {status}"},
            {"type": "mrkdwn", "text": f"*:stopwatch: Duration*\n{results['total_run_duration']}"},
            {"type": "mrkdwn", "text": f"*:test_tube: Tests*\n{results['passed']} / {results['total']}"},
            {"type": "mrkdwn", "text": f"*:chart_with_upwards_trend: Pass Rate*\n{results['pass_rate']}% ({results['passed']}/{results['total']})"}
        ]
    })
    
    blocks.append({"type": "divider"})
    
    # 실행 정보
    blocks.append({
        "type": "section",
        "fields": [
            {"type": "mrkdwn", "text": f"*:hash: Run*\n#{results['run_number']}"},
            {"type": "mrkdwn", "text": f"*:bust_in_silhouette: User*\n{os.getenv('USERNAME', 'user')}"},
            {"type": "mrkdwn", "text": f"*:arrow_forward: Started*\n{results['start_date_str']} {results['start_time_str']}"},
            {"type": "mrkdwn", "text": f"*:checkered_flag: Ended*\n{results['start_date_str']} {results['end_time_str']}"}
        ]
    })
    
    blocks.append({"type": "divider"})
    
    # Statistics
    stats_text = "```\n"
    stats_text += "┌─────────────────────────┬────────────────────┬───────────────────┐\n"
    stats_text += "│                         │           executed │            failed │\n"
    stats_text += "├─────────────────────────┼────────────────────┼───────────────────┤\n"
    stats_text += f"│              iterations │{str(results['iterations']).rjust(19)} │{'0'.rjust(18)} │\n"
    stats_text += "├─────────────────────────┼────────────────────┼───────────────────┤\n"
    stats_text += f"│                requests │{str(results['total_requests']).rjust(19)} │{'0'.rjust(18)} │\n"
    stats_text += "├─────────────────────────┼────────────────────┼───────────────────┤\n"
    stats_text += f"│            test-scripts │{str(results['test_scripts']).rjust(19)} │{'0'.rjust(18)} │\n"
    stats_text += "├─────────────────────────┼────────────────────┼───────────────────┤\n"
    stats_text += f"│      prerequest-scripts │{str(results['prerequest_scripts']).rjust(19)} │{'0'.rjust(18)} │\n"
    stats_text += "├─────────────────────────┼────────────────────┼───────────────────┤\n"
    stats_text += f"│              assertions │{str(results['total']).rjust(19)} │{str(results['failed']).rjust(18)} │\n"
    stats_text += "├─────────────────────────┴────────────────────┴───────────────────┤\n"
    stats_text += f"│ total run duration: {results['total_run_duration'].ljust(46)} │\n"
    stats_text += "├──────────────────────────────────────────────────────────────────┤\n"
    stats_text += f"│ total data received: {results['total_data_received']} (approx)".ljust(66) + "│\n"
    stats_text += "├──────────────────────────────────────────────────────────────────┤\n"
    stats_text += f"│ average response time: {results['avg_response_time']} [min: {results['min_response_time']}, max: {results['max_response_time']}]".ljust(66) + "│\n"
    stats_text += "└──────────────────────────────────────────────────────────────────┘\n"
    stats_text += "```"
    
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": stats_text}})
    
    # 실패 리스팅
    if results['failure_listing_items']:
        blocks.append({"type": "divider"})
        
        show_count = min(10, len(results['failure_listing_items']))
        failure_text = "```\n  #  failure         detail\n"
        
        for i in range(show_count):
            item = results['failure_listing_items'][i]
            num_str = str(item['number']).rjust(2)
            type_str = item['errorType'].ljust(15)
            failure_text += f" {num_str}.  {type_str}  {item['assertionName']}\n"
            if item['errorMessage']:
                failure_text += f"                     {item['errorMessage']}\n"
            failure_text += f"                     at {item['location']}\n"
            failure_text += f"                     inside \"{item['requestPath']}\"\n"
        
        if len(results['failure_listing_items']) > show_count:
            remaining = len(results['failure_listing_items']) - show_count
            failure_text += f"\n ... and {remaining} more failures\n"
        
        failure_text += "```"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": failure_text}})
    
    blocks.append({"type": "divider"})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f":globe_with_meridians: Barogo QC | :art: Dark theme | :file_folder: {results['report_path']}"}]})
    
    if send_slack_message(SLACK_WEBHOOK_URL, {"blocks": blocks}):
        print_color("  Message sent!", Colors.GREEN)
    else:
        print_color("  Message failed", Colors.YELLOW)
    
    # HTML 리포트 업로드
    if os.path.exists(results['report_path']):
        print_color("Uploading HTML report...", Colors.YELLOW)
        upload_slack_file(
            results['report_path'],
            SLACK_API_TOKEN,
            SLACK_CHANNEL,
            f"{collection_name} Report - {results['start_date_str']} {results['start_time_str']}",
            "Test report - Dark theme, compact view"
        )


def main():
    """메인 함수"""
    parser = argparse.ArgumentParser(description='Newman API Test Runner')
    parser.add_argument('-c', '--collection', default=DEFAULT_COLLECTION, help='Postman collection file path')
    parser.add_argument('-e', '--environment', default=DEFAULT_ENVIRONMENT, help='Postman environment file path')
    parser.add_argument('-d', '--report-dir', default=REPORT_DIR, help='Report directory')
    
    args = parser.parse_args()
    
    collection_path = args.collection
    environment_path = args.environment
    report_dir = args.report_dir
    
    # Collection 이름 가져오기
    collection_name = get_collection_name(collection_path)
    
    # Collection JSON 로드
    try:
        with open(collection_path, 'r', encoding='utf-8') as f:
            collection_json = json.load(f)
    except Exception as e:
        print_color(f"Error loading collection: {e}", Colors.RED)
        sys.exit(1)
    
    # Newman 실행
    results = run_newman(collection_path, environment_path, report_dir, collection_name, collection_json)
    
    # 실패 리포트 HTML 생성
    if results['failed'] > 0:
        generate_failure_html(results, collection_name, report_dir)
    
    # Slack 알림
    send_slack_results(results, collection_name)
    
    # 리포트 열기
    if os.path.exists(results['report_path']):
        print_color(f"\nLocal report: {results['report_path']}", Colors.GRAY)
        if sys.platform == 'win32':
            os.startfile(results['report_path'])
    
    # 종료
    exit_color = Colors.GREEN if results['failed'] == 0 else Colors.RED
    print_color("\nDone!\n", exit_color)
    
    sys.exit(0 if results['failed'] == 0 else 1)


if __name__ == "__main__":
    main()