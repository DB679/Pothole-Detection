# geolocation.py
import cv2
import geocoder
import time
import os
import requests
import base64
import json
from datetime import datetime
from ultralytics import YOLO
import threading
import sys
import shutil
import numpy as np
from concurrent.futures import ThreadPoolExecutor
import signal

# Graceful shutdown flag
stop_signal_received = False

def handle_stop_signal(signum, frame):
    global stop_signal_received, running
    print("🛑 Stop signal received. Cleaning up...")
    stop_signal_received = True
    running = False

signal.signal(signal.SIGTERM, handle_stop_signal)
signal.signal(signal.SIGINT, handle_stop_signal)

# CONFIG
API_SERVER = "http://localhost:5000"     # Flask app
PUSH_FRAME_ENDPOINT = f"{API_SERVER}/api/detection/push_frame"
CREATE_COMPLAINT_ENDPOINT = f"{API_SERVER}/api/complaints"
GOOGLE_GEO_API_KEY = os.environ.get("GOOGLE_GEO_API_KEY")  # optional - set env var if you want Google Geolocation
MODEL_PATH = r"C:\Users\DEV\Desktop\7th sem mp\ro2\weights\best.pt"
OUTPUT_DIR = "pothole_captures"
os.makedirs(OUTPUT_DIR, exist_ok=True)

# Flag to use browser-provided location
USE_BROWSER_LOCATION = True
BROWSER_LOCATION_ENDPOINT = f"{API_SERVER}/api/location/update"

# Load YOLO model
model = YOLO(MODEL_PATH)

# Camera settings
cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)  # Use DirectShow for better performance on Windows
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
cap.set(cv2.CAP_PROP_FPS, 60)
cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))

frame_skip = 2
frame_count = 0
capture_interval = 3
last_capture_time = 0
last_frame_push = 0
frame_push_interval = 0.016

# Pre-allocate frame
frame_small = np.zeros((480, 640, 3), dtype=np.uint8)

# Global detection states
last_detection_box = None
detection_active = False

# Thread pool
thread_pool = ThreadPoolExecutor(max_workers=4)

# ---- Helper Functions ----

def encode_frame_to_base64(frame):
    _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return base64.b64encode(buffer).decode('utf-8')

import requests

def get_precise_location():
    """
    Tries to read location from browser GPS (via /api/location POST from JS),
    otherwise falls back to IP-based location.
    """
    try:
        # Try reading latest GPS coordinates from file written by frontend
        if os.path.exists("frontend_location.json"):
            with open("frontend_location.json", "r") as f:
                data = json.load(f)
                lat = data.get("latitude")
                lon = data.get("longitude")
                acc = data.get("accuracy", 10)
                if lat and lon:
                    return lat, lon, acc

        # Fallback to IP-based geolocation if GPS not found
        g = geocoder.ip('me')
        if g.latlng:
            lat, lon = g.latlng
            return lat, lon, 100  # low accuracy (fallback)
        else:
            print("⚠️ Could not determine location via IP.")
            return None, None, None
    except Exception as e:
        print(f"Error fetching location: {e}")
        return None, None, None


# ---- Detection Logic ----

def preprocess_frame(frame):
    return cv2.resize(frame, (640, 480), interpolation=cv2.INTER_LINEAR)

def process_detections(frame):
    detection_thread = threading.Thread(target=run_detection, args=(frame.copy(),), daemon=True)
    detection_thread.start()

def run_detection(frame):
    try:
        global last_capture_time, last_detection_box, detection_active
        detection_active = True

        results = model(frame, stream=True)
        for r in results:
            for box in r.boxes:
                conf = float(box.conf[0])
                if conf > 0.6:
                    last_detection_box = box.xyxy[0].tolist()
                    now = time.time()
                    if now - last_capture_time > capture_interval:
                        last_capture_time = now
                        thread_pool.submit(handle_detection, frame.copy(), conf, box)

    except Exception as e:
        print(f"Detection error: {e}")
    finally:
        detection_active = False

def handle_detection(frame, conf, box):
    try:
        lat, lon, accuracy = get_precise_location()
        if lat is None or lon is None:
            print("⚠ Location unavailable - skipping save")
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        img_name = f"pothole_{timestamp}.jpg"
        img_path = os.path.join(OUTPUT_DIR, img_name)

        # Draw bounding box
        box_coords = box.xyxy[0].tolist()
        marked_frame = frame.copy()
        cv2.rectangle(
            marked_frame,
            (int(box_coords[0]), int(box_coords[1])),
            (int(box_coords[2]), int(box_coords[3])),
            (0, 255, 0),
            2
        )
        cv2.imwrite(img_path, marked_frame)

        print(f"📸 Saved {img_name} lat={lat}, lon={lon}, conf={conf:.2f}, acc={accuracy}")

        # --- Send detection directly to Flask API ---
        files = {'image': open(img_path, 'rb')}
        data = {
            'location': 'Auto-detected area',
            'latitude': str(lat),
            'longitude': str(lon),
            'confidence': str(conf),
            'reportedBy': 'System',
            'reportedDate': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

        try:
            resp = requests.post(CREATE_COMPLAINT_ENDPOINT, data=data, files=files, timeout=10)
            if resp.status_code in (200, 201):
                print(f"✅ Complaint uploaded successfully — lat={lat}, lon={lon}")
            else:
                print(f"⚠️ Complaint upload failed — {resp.status_code}: {resp.text}")
        except Exception as e:
            print(f"❌ Error uploading complaint: {e}")
        finally:
            files['image'].close()

    except Exception as e:
        print(f"Error handling detection: {e}")


def compress_frame(frame):
    try:
        encode_param = [cv2.IMWRITE_JPEG_QUALITY, 80]
        _, buffer = cv2.imencode('.jpg', frame, encode_param)
        return buffer
    except Exception as e:
        print(f"Compression error: {e}")
        return None

def push_frame_to_server(frame):
    try:
        small_frame = cv2.resize(frame, (640, 480), interpolation=cv2.INTER_NEAREST)
        if last_detection_box is not None:
            cv2.rectangle(small_frame,
                          (int(last_detection_box[0]), int(last_detection_box[1])),
                          (int(last_detection_box[2]), int(last_detection_box[3])),
                          (0, 255, 0), 2)
        compressed = compress_frame(small_frame)
        if compressed is not None:
            b64 = base64.b64encode(compressed).decode('utf-8')
            requests.post(PUSH_FRAME_ENDPOINT,
                          json={"frame": b64, "timestamp": time.time()},
                          timeout=0.5)
    except Exception:
        pass

def send_detection(img_path, lat, lon, conf):
    """Send detected pothole details (image + location) to Flask backend."""
    try:
        url = "http://127.0.0.1:5000/api/complaints"
        data = {
            "latitude": lat,
            "longitude": lon,
            "confidence": conf,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        files = {"image": open(img_path, "rb")}

        response = requests.post(url, data=data, files=files, timeout=10)

        if response.status_code == 200:
            print(f"✅ Complaint uploaded successfully — lat={lat}, lon={lon}")
            print(f"✅ Complaint saved: {response.json()}")
        else:
            print(f"❌ Failed to upload complaint: {response.status_code} - {response.text}")

    except Exception as e:
        print(f"Error uploading complaint: {e}")


# ---- Cleanup ----

def cleanup_resources():
    global cap, thread_pool, running
    print("Cleaning up resources...")
    running = False

    if thread_pool:
        try:
            thread_pool.shutdown(wait=True, cancel_futures=True)
        except:
            pass

    if cap:
        try:
            cap.release()
            cap = None
            print("✅ Camera released inside cleanup.")
        except:
            pass

    try:
        cv2.destroyAllWindows()
        for i in range(5):
            cv2.waitKey(1)
    except:
        pass

    print("Cleanup complete.")

# ---- Main Execution ----
print("✅ geolocation.py started. Press Ctrl+C to stop.")

running = True
try:
    while running and not stop_signal_received:
        ret, frame = cap.read()
        if not ret:
            print("Camera read failed")
            break

        frame_count += 1
        current_time = time.time()

        if frame_count % frame_skip == 0 and not detection_active:
            try:
                frame_for_detection = frame.copy()
                thread_pool.submit(run_detection, frame_for_detection)
            except Exception as e:
                print(f"Error starting detection: {e}")

        if current_time - last_frame_push >= frame_push_interval:
            last_frame_push = current_time
            try:
                thread_pool.submit(push_frame_to_server, frame.copy())
            except Exception as e:
                print(f"Error pushing frames: {e}")
                running = False
                break

except KeyboardInterrupt:
    print("🛑 Interrupted by user")
except Exception as e:
    print(f"Fatal error in geolocation: {e}")
finally:
    running = False
    stop_signal_received = True
    try:
        cap.release()
        cv2.destroyAllWindows()
        print("✅ Camera released manually in finally block.")
    except Exception as e:
        print("⚠ Error releasing camera:", e)
    cleanup_resources()
    print("geolocation.py exiting")
