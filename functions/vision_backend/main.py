import time
import logging
import os
from flask import Request, make_response, jsonify
import zcatalyst_sdk

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def add_cors(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    return response

# Validators
def is_valid_filename(filename):
    valid_ext = ('.jpg', '.jpeg', '.png', '.webp', '.heic', '.bmp')
    return filename.lower().endswith(valid_ext)

def is_valid_image_bytes(data):
    if len(data) < 12: return False
    jpeg_sig = b'\xFF\xD8\xFF'
    png_sig  = b'\x89PNG\r\n\x1a\n'
    webp_sig = b'RIFF'
    if data.startswith(jpeg_sig): return True
    if data.startswith(png_sig): return True
    if data.startswith(webp_sig) and data[8:12] == b'WEBP': return True
    return False

def handler(request: Request):
    try:
        if request.method == 'OPTIONS':
            return add_cors(make_response('', 204))

        logger.info("========== INCOMING REQUEST ==========")
        mode = request.args.get('mode') or request.form.get('mode') or (request.get_json(silent=True) or {}).get("mode")
        logger.info(f"MODE: {mode}")

        # --- MODE: START ---
        if mode == "start":
            ticket_id = str(int(time.time() * 1000))
            app = zcatalyst_sdk.initialize()
            
            data = request.get_json(silent=True) or request.form
            user_text = data.get("user_text") or request.args.get("user_text")
            
            uploaded_file = None
            file_data = None
            
            if request.files:
                first_key = next(iter(request.files))
                uploaded_file = request.files[first_key]
                if uploaded_file.filename and not is_valid_filename(uploaded_file.filename):
                    return add_cors(make_response(jsonify({"error": "Invalid file extension. Use JPG/PNG."}), 400))
            elif len(request.data) > 0:
                file_data = request.data
            else:
                image_url = data.get("image_url")
                if image_url:
                    try:
                        import requests as req
                        response = req.get(image_url, timeout=30)
                        response.raise_for_status()
                        file_data = response.content
                        if not is_valid_image_bytes(file_data):
                             return add_cors(make_response(jsonify({"error": "File is not a recognized image (JPG/PNG required)."}), 400))
                    except Exception as download_error:
                        return add_cors(make_response(jsonify({"error": "Could not download image from URL"}), 400))

            status_msg = ""
            file_id = None
            try:
                filestore = app.filestore()
                folder = filestore.folder('uploads')
                filename = f"{ticket_id}.jpg"
                temp_path = f"/tmp/{filename}"
                saved = False
                if uploaded_file: uploaded_file.save(temp_path); saved = True
                elif file_data:
                    with open(temp_path, 'wb') as f: f.write(file_data)
                    saved = True
                else: return add_cors(make_response(jsonify({"error": "No image data found"}), 400))
                
                if saved:
                    with open(temp_path, 'rb') as file_stream:
                        file_details = folder.upload_file(filename, file_stream)
                    file_id = file_details.get('id')
                    try: os.remove(temp_path)
                    except: pass
                    status_msg = "Image received. AI analyzing..."
            except Exception as e:
                return add_cors(make_response(jsonify({"error": f"Storage Error: {str(e)}"}), 500))

            table = app.datastore().table('tickets')
            row_data = {'image_url': ticket_id, 'diagnosis': status_msg, 'status': 'Pending'}
            if file_id: row_data['file_id'] = file_id
            table.insert_row(row_data)
            
            if file_id:
                try:
                    functions = app.functions()
                    functions.execute('process_image', {'ticket_id': ticket_id, 'file_id': file_id, 'user_message': user_text})
                except Exception as e: logger.error(f"Trigger failed: {e}")
            
            return add_cors(make_response(jsonify({"status": "processing", "ticket_id": ticket_id}), 200))

        # --- MODE: CHECK ---
        elif mode == "check":
            data = request.get_json(silent=True) or request.form
            ticket_id = data.get("ticket_id") or request.args.get("ticket_id")
            app = zcatalyst_sdk.initialize()
            zcql = app.zcql()
            query = f"SELECT diagnosis, status FROM tickets WHERE image_url = '{ticket_id}'"
            result = zcql.execute_query(query)
            if result and len(result) > 0:
                row = result[0].get('tickets')
                status = row.get('status')
                diagnosis = row.get('diagnosis')
                if status in ['Completed', 'Failed']:
                    return add_cors(make_response(jsonify({"status": "completed", "diagnosis": diagnosis, "final_status": status}), 200))
            return add_cors(make_response(jsonify({"status": "processing"}), 200))

        # --- MODE: CHAT (Updated with Session Timeout) ---
        elif mode == "chat":
            data = request.get_json(silent=True) or request.form
            ticket_id = data.get("ticket_id")
            user_message = data.get("message")
            app = zcatalyst_sdk.initialize()
            zcql = app.zcql()
            file_id = None
            
            # A. AUTO-DETECT CONTEXT
            if not ticket_id:
                try:
                    # Get Last Ticket
                    query = "SELECT image_url, file_id FROM tickets ORDER BY CREATEDTIME DESC LIMIT 1"
                    result = zcql.execute_query(query)
                    
                    if result and len(result) > 0:
                        row = result[0].get('tickets')
                        latest_ticket_id = row.get('image_url')
                        latest_file_id = row.get('file_id')
                        
                        # --- SESSION TIMEOUT CHECK (15 Minutes) ---
                        is_active = False
                        current_ms = int(time.time() * 1000)
                        
                        try:
                            # Parse Ticket Timestamp
                            if str(latest_ticket_id).startswith("TEST-"):
                                # Test ID format: TEST-1700000000 (Seconds)
                                t_ts = int(latest_ticket_id.split('-')[1]) * 1000
                            else:
                                # Real ID format: 1700000000000 (Milliseconds)
                                t_ts = int(latest_ticket_id)
                            
                            # Calculate Age in Minutes
                            diff_mins = (current_ms - t_ts) / 1000 / 60
                            
                            if diff_mins < 15: # <--- 15 MINUTE TIMEOUT
                                is_active = True
                                ticket_id = latest_ticket_id
                                file_id = latest_file_id
                                logger.info(f"Active Context Found ({int(diff_mins)}m ago)")
                            else:
                                logger.info(f" Context Expired ({int(diff_mins)}m ago). ignoring.")
                        except:
                            logger.warning("Could not parse timestamp, ignoring context.")
                        
                        # If not active, we return error so Zobot shows Welcome
                        if not is_active:
                            return add_cors(make_response(jsonify({"error": "No active session."}), 200))

                    else:
                        return add_cors(make_response(jsonify({"error": "No tickets found."}), 200))
                except Exception as e: logger.error(f"Smart Lookup Failed: {e}")

            # B. SPECIFIC LOOKUP
            elif ticket_id and not file_id:
                 try:
                    query = f"SELECT file_id FROM tickets WHERE image_url = '{ticket_id}'"
                    result = zcql.execute_query(query)
                    if result: file_id = result[0].get('tickets', {}).get('file_id')
                 except: pass

            if file_id is not None and ticket_id:
                try:
                    functions = app.functions()
                    functions.execute('process_image', {'ticket_id': ticket_id, 'file_id': file_id, 'user_message': user_message})
                    return add_cors(make_response(jsonify({"status": "processing_chat", "ticket_id": ticket_id}), 200))
                except Exception as e:
                    return add_cors(make_response(jsonify({"error": str(e)}), 500))
            else:
                 return add_cors(make_response(jsonify({"error": "Context not found"}), 200))

        # --- MODE: STATS ---
        elif mode == "stats":
            app = zcatalyst_sdk.initialize()
            zcql = app.zcql()
            try:
                query = "SELECT image_url, status, diagnosis, CREATEDTIME FROM tickets ORDER BY CREATEDTIME DESC LIMIT 100"
                result = zcql.execute_query(query)
                total_scans = 0 if not result else len(result)
                completed_count = 0
                failed_count = 0
                recent_activity = []
                if result:
                    for i, row in enumerate(result):
                        ticket = row.get('tickets')
                        s = ticket.get('status')
                        if s == 'Completed': completed_count += 1
                        elif s == 'Failed': failed_count += 1
                        if i < 5: recent_activity.append(ticket)
                return add_cors(make_response(jsonify({"total": total_scans, "completed": completed_count, "failed": failed_count, "recent": recent_activity}), 200))
            except Exception as e:
                return add_cors(make_response(jsonify({"error": str(e)}), 500))

        # --- MODE: TEST INIT ---
        elif mode == "test_init":
            app = zcatalyst_sdk.initialize()
            ticket_id = f"TEST-{int(time.time())}"
            dummy_diagnosis = (" **TEST RESULT (Simulated)**\n1. Device: Cisco 2960 Switch\n2. Status: Port 1 LED is Amber (Link Error). System Fan OK.\n3. Recommendation: Inspect cable on Port 1.")
            table = app.datastore().table('tickets')
            table.insert_row({'image_url': ticket_id, 'diagnosis': dummy_diagnosis, 'status': 'Completed', 'file_id': 0})
            return add_cors(make_response(jsonify({"status": "success", "ticket_id": ticket_id}), 200))

        elif mode == "wakeup":
            return add_cors(make_response(jsonify({"status": "awake"}), 200))
        else:
            return add_cors(make_response(jsonify({"error": "Invalid mode"}), 400))

    except Exception as e:
        logger.error(f"CRITICAL: {str(e)}")
        return add_cors(make_response(jsonify({"error": str(e)}), 500))