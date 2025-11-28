import logging
import os
import google.generativeai as genai
from google.generativeai.types import HarmCategory, HarmBlockThreshold
import zcatalyst_sdk

# CONFIGURATION
MY_API_KEY = os.environ.get('MY_API_KEY') 
MODEL_NAME = 'gemini-2.5-flash'

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def handler(context, basicio):
    ticket_id = None
    
    try:
        logger.info("=== WORKER STARTED ===")
        ticket_id = basicio.get_argument('ticket_id')
        file_id = basicio.get_argument('file_id')
        user_message = basicio.get_argument('user_message') 
        
        logger.info(f"Ticket: {ticket_id}, File: {file_id}")
        
        app = zcatalyst_sdk.initialize()
        zcql = app.zcql()
        
        status_text = 'AI answering...' if user_message else 'AI analyzing image...'
        zcql.execute_query(f"UPDATE tickets SET diagnosis = '{status_text}', status = 'Processing' WHERE image_url = '{ticket_id}'")
        
        if not MY_API_KEY: raise Exception("API Key not found")
        genai.configure(api_key=MY_API_KEY)
        
        # --- DETECT TEST MODE ---
        is_test_mode = str(ticket_id).startswith("TEST")
        file_bytes = None
        
        if not is_test_mode:
            try:
                filestore = app.filestore()
                folder = filestore.folder('uploads')
                file_bytes = folder.download_file(file_id)
                logger.info(f"✅ Downloaded image bytes: {len(file_bytes)}")
            except Exception as dl_error:
                logger.error(f"Download failed: {dl_error}")
                raise Exception("Could not retrieve image file.")
        else:
            logger.info(" Test Mode detected. Skipping file download.")

        safety_settings = {
            HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT: HarmBlockThreshold.BLOCK_NONE,
            HarmCategory.HARM_CATEGORY_HARASSMENT: HarmBlockThreshold.BLOCK_NONE,
            HarmCategory.HARM_CATEGORY_HATE_SPEECH: HarmBlockThreshold.BLOCK_NONE,
            HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT: HarmBlockThreshold.BLOCK_NONE,
        }
        model = genai.GenerativeModel(MODEL_NAME, safety_settings=safety_settings)
        
        # --- PROMPT LOGIC ---
        if is_test_mode:
            # SIMULATION PROMPT (Updated to be STRICT)
            system_prompt = f"""
            You are Optix AI. The user is in SIMULATION MODE.
            There is NO real image. You are discussing a "Simulated Cisco Catalyst 2960 Switch".
            The simulated issue is: "Port 1 LED is Amber (Link Error)".
            
            User Question: "{user_message}"
            
            INSTRUCTIONS:
            1. Answer the user's question hypothetically based on this simulated scenario.
            2. If the user asks GIBBERISH (e.g. 'blablabla') or IRRELEVANT questions:
               REPLY EXACTLY THIS: "This bot is for technical analysis only. Please attach a picture and relevant details."
            
            Keep answer under 300 characters.
            """
            response = model.generate_content(system_prompt)
            
        elif user_message:
            # REAL CHAT PROMPT (Strict)
            system_prompt = f"""
            You are 'Optix AI', a strict IT Hardware support assistant.
            The user is asking a follow-up question about the attached image.
            
            USER QUESTION: "{user_message}"
            
            INSTRUCTIONS:
            1. If valid technical inquiry, answer it briefly.
            2. If GIBBERISH (e.g. 'blablabla', 'asdf') or IRRELEVANT:
               REPLY EXACTLY THIS: "This bot is for technical analysis only. Please attach a picture and relevant details."
            
            Keep valid answers under 300 characters.
            """
            response = model.generate_content([system_prompt, {"mime_type": "image/jpeg", "data": file_bytes}])
            
        else:
            # REAL INITIAL ANALYSIS
            system_prompt = """
            Analyze this IT hardware image professionally:
            1. Device Type: Identify the equipment.
            2. Status: Analyze lights, ports, and visible cables.
            3. Issues: Note any damage or connection errors.
            4. Fix: Recommended action.
            If the device looks fine : list out common trouble shooting methods
            
            Keep response under 300 characters.
            """
            response = model.generate_content([system_prompt, {"mime_type": "image/jpeg", "data": file_bytes}])

        diagnosis = "Error: No response from AI."
        if response.candidates and response.candidates[0].content.parts:
             diagnosis = response.candidates[0].content.parts[0].text
        elif hasattr(response, 'text'):
             diagnosis = response.text
             
        logger.info(f"✅ AI Response: {diagnosis[:50]}...")
        
        diagnosis_escaped = diagnosis.replace("'", "''")
        zcql.execute_query(f"UPDATE tickets SET diagnosis = '{diagnosis_escaped}', status = 'Completed' WHERE image_url = '{ticket_id}'")
        
        return {"success": True}
        
    except Exception as e:
        logger.error(f"=== WORKER FAILED: {str(e)} ===")
        if ticket_id:
            try:
                app = zcatalyst_sdk.initialize()
                zcql = app.zcql()
                err_msg = str(e).replace("'", "")[:100]
                zcql.execute_query(f"UPDATE tickets SET diagnosis = 'Error: {err_msg}', status = 'Failed' WHERE image_url = '{ticket_id}'")
            except:
                pass
        return {"success": False, "error": str(e)}