# app.py
from flask import Flask, request, jsonify, send_from_directory, redirect, session
from flask_cors import CORS
import sqlite3
import os
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from datetime import datetime
import threading
import time
import base64
import cv2
import psutil
import subprocess
import sys
import json

app = Flask(__name__)
app.secret_key = 'your-secret-key-here'

# Configure CORS
CORS(app, resources={r"/api/*": {"origins": ["http://localhost:5173", "http://localhost:5000"], "supports_credentials": True}})

# Upload folder
UPLOAD_FOLDER = "static/uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# -------------------------
# Database init
# -------------------------
def init_db():
    conn = sqlite3.connect("database.db")
    cursor = conn.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE,
        password TEXT,
        role TEXT CHECK(role IN ('admin', 'user'))
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS complaints (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        location TEXT,
        latitude REAL,
        longitude REAL,
        status TEXT,
        confidence REAL,
        image_path TEXT,
        reporter_email TEXT,
        reported_date TEXT
    )
    """)

    # create admin if not present
    cursor.execute("SELECT * FROM users WHERE role='admin'")
    if not cursor.fetchone():
        cursor.execute(
            "INSERT INTO users (email, password, role) VALUES (?, ?, ?)",
            ("admin@pothole.com", generate_password_hash("admin123"), "admin")
        )

    conn.commit()
    conn.close()

init_db()

def get_db():
    return sqlite3.connect("database.db")

# -------------------------
# Authentication endpoints
# -------------------------
@app.route("/login", methods=["POST"])
def login():
    try:
        data = request.json
        email = data["email"]
        password = data["password"]

        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE email=?", (email,))
        user = cursor.fetchone()
        conn.close()

        if user and check_password_hash(user[2], password):
            session['user_email'] = email
            session['user_role'] = user[3]
            if user[3] == 'admin':
                redirect_url = '/index.html'
            else:
                redirect_url = '/users.html'
            return jsonify({"message": "Login successful", "role": user[3], "redirect": redirect_url}), 200

        return jsonify({"message": "Invalid credentials"}), 401
    except Exception as e:
        print("Login error:", e)
        return jsonify({"message": "Server error"}), 500

@app.route("/register", methods=["POST"])
def register():
    conn = None
    try:
        data = request.json
        email = data.get("email")
        password = data.get("password")
        role = data.get("role", "user")

        if not email or not password:
            return jsonify({"message": "Email and password are required"}), 400
        if role not in ['admin', 'user']:
            return jsonify({"message": "Invalid role specified"}), 400

        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE email=?", (email,))
        if cursor.fetchone():
            return jsonify({"message": "Email already registered"}), 400

        hashed_password = generate_password_hash(password)
        cursor.execute("INSERT INTO users (email, password, role) VALUES (?, ?, ?)", (email, hashed_password, role))
        conn.commit()
        conn.close()
        return jsonify({"message": "Registration successful"}), 201
    except Exception as e:
        print("Registration error:", e)
        if conn:
            conn.close()
        return jsonify({"message": "Registration failed"}), 500

# -------------------------
# Complaints API (create & list)
# -------------------------
@app.route("/api/complaints", methods=["POST"])
def api_create_complaint():
    try:
        image = request.files.get("image")
        location = request.form.get("location", "Auto-detected area")
        latitude = request.form.get("latitude")
        longitude = request.form.get("longitude")
        confidence = request.form.get("confidence")
        reporter = request.form.get("reportedBy", "System")
        reported_date = request.form.get("reportedDate", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

        if not image:
            print("❌ No image received in POST")
            return jsonify({"error": "Image is required"}), 400

        # Convert numeric fields safely
        try:
            latitude = float(latitude) if latitude not in (None, "", "null") else None
            longitude = float(longitude) if longitude not in (None, "", "null") else None
            confidence = float(confidence) if confidence not in (None, "", "null") else None
        except ValueError:
            print("⚠️ Invalid numeric values received")
            latitude, longitude, confidence = None, None, None

        filename = secure_filename(f"pothole_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{image.filename}")
        image_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        image.save(image_path)

        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO complaints (location, latitude, longitude, status, confidence, image_path, reporter_email, reported_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            location or "Auto-detected area",
            latitude,
            longitude,
            "pending",
            confidence,
            filename,
            reporter,
            reported_date
        ))

        complaint_id = cursor.lastrowid
        conn.commit()

        new_complaint = {
            "id": complaint_id,
            "location": location or "Auto-detected area",
            "latitude": latitude,
            "longitude": longitude,
            "status": "pending",
            "confidence": confidence,
            "image_url": f"/uploads/{filename}",
            "reporter": reporter,
            "reported_date": reported_date
        }

        conn.close()
        print(f"✅ Complaint saved: {new_complaint}")
        return jsonify({"message": "Complaint recorded", "complaint": new_complaint}), 201

    except Exception as e:
        print("❌ Error creating complaint:", e)
        return jsonify({"error": "Failed to create complaint"}), 500

@app.route("/api/complaints", methods=["GET"])
def get_all_complaints():
    conn = get_db()
    cursor = conn.cursor()
    # Order by reported_date DESC to get newest first
    cursor.execute("SELECT * FROM complaints ORDER BY reported_date DESC")
    rows = cursor.fetchall()
    conn.close()

    complaints = []
    for r in rows:
        complaint = {
            "id": r[0],
            "location": r[1],
            "latitude": r[2],
            "longitude": r[3],
            "status": r[4] or "pending",  # Default to pending if None
            "confidence": r[5],
            "image_url": f"/uploads/{r[6]}" if r[6] else None,
            "reporter": r[7],
            "reported_date": r[8]
        }
        complaints.append(complaint)
    return jsonify(complaints), 200

@app.route("/api/complaints/<int:id>", methods=["PUT"])
def update_complaint_status(id):
    new_status = request.json.get("status")
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE complaints SET status=? WHERE id=?", (new_status, id))
    conn.commit()
    conn.close()
    return jsonify({"message": "Status updated"}), 200

# Serve uploaded images
@app.route("/uploads/<path:name>")
def serve_image(name):
    return send_from_directory(app.config['UPLOAD_FOLDER'], name)

# -------------------------
# Detection global variables
# -------------------------
camera = None
camera_active = False
frame_buffer = None      # will hold the latest frame (numpy array)
frame_buffer_lock = threading.Lock()
detection_process = None

@app.route("/api/detection/start", methods=["POST"])
def start_detection():
    global detection_process
    if 'user_email' not in session:
        return jsonify({"message": "Unauthorized"}), 401

    if detection_process is not None and detection_process.poll() is None:
        return jsonify({"message": "Detection already running"}), 200

    try:
        # Use same Python interpreter to start geolocation.py
        p = subprocess.Popen([sys.executable, "geolocation.py"], 
                           stdout=subprocess.PIPE, 
                           stderr=subprocess.PIPE,
                           creationflags=subprocess.CREATE_NEW_CONSOLE)
        detection_process = p
        return jsonify({"message": "Detection started"}), 200
    except Exception as e:
        print("Error starting detection:", e)
        return jsonify({"message": f"Failed to start detection: {e}"}), 500

@app.route("/api/detection/stop", methods=["POST"])
def stop_detection():
    global detection_process, frame_buffer
    if 'user_email' not in session:
        return jsonify({"message": "Unauthorized"}), 401

    try:
        if detection_process is not None and detection_process.poll() is None:
            print("🛑 Sending stop signal to geolocation.py ...")

            # Send graceful SIGTERM signal (handled inside geolocation.py)
            detection_process.terminate()

            try:
                detection_process.wait(timeout=5)  # allow script to clean up
            except Exception:
                print("⚠️ Force-killing detection process...")
                detection_process.kill()

            detection_process = None
            frame_buffer = None  # clear any frames

        # Ensure OpenCV windows and camera threads close
        try:
            cv2.destroyAllWindows()
            print("✅ Detection process stopped and camera released")
        except Exception as e:
            print("⚠️ Error closing camera:", e)

        return jsonify({"message": "Detection stopped"}), 200

    except Exception as e:
        print("Error stopping detection:", e)
        return jsonify({"message": f"Failed to stop detection: {e}"}), 500

# Endpoint for external scripts to push the latest frame (base64 image)
@app.route("/api/detection/push_frame", methods=["POST"])
def push_frame():
    global frame_buffer
    try:
        data = request.get_json()
        image_b64 = data.get("frame")
        if not image_b64:
            return jsonify({"message": "No frame provided"}), 400

        # decode and convert to numpy array
        img_data = base64.b64decode(image_b64)
        nparr = np.frombuffer(img_data, np.uint8)
        frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

        with frame_buffer_lock:
            frame_buffer = frame.copy()

        return jsonify({"message": "Frame received"}), 200
    except Exception as e:
        print("Error in push_frame:", e)
        return jsonify({"message": "Server error"}), 500

# Endpoint used by front-end to fetch the latest frame (as base64)
@app.route("/api/detection/frame")
def get_latest_frame():
    global frame_buffer
    try:
        with frame_buffer_lock:
            if frame_buffer is None:
                return jsonify({"message": "No frame available"}), 404
            _, buffer = cv2.imencode('.jpg', frame_buffer)
            frame_base64 = base64.b64encode(buffer).decode('utf-8')
        return jsonify({"frame": frame_base64, "timestamp": time.time()}), 200
    except Exception as e:
        print("Error returning latest frame:", e)
        return jsonify({"message": "Server error"}), 500
# -------------------------
# Browser location receiver
# -------------------------
@app.route("/api/location/update", methods=["POST"])
def update_browser_location():
    """Receive location from users.html (browser-based)"""
    try:
        data = request.get_json()
        lat = data.get("latitude")
        lon = data.get("longitude")
        accuracy = data.get("accuracy")
        app.logger.info(f"📍 Browser location received: lat={lat}, lon={lon}, acc={accuracy}")
        # You can store it globally or in session if needed
        session["browser_location"] = {"lat": lat, "lon": lon, "acc": accuracy}
        return jsonify({"message": "Location updated"}), 200
    except Exception as e:
        print("Error updating browser location:", e)
        return jsonify({"message": "Failed to update location"}), 500
    
@app.route("/api/save_location", methods=["POST"])
def save_location():
    try:
        data = request.get_json()
        with open("frontend_location.json", "w") as f:
            json.dump(data, f)
        print(f"📍 Saved precise browser location: {data}")
        return jsonify({"status": "ok"}), 200
    except Exception as e:
        print(f"Error saving location: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/session_browser_location", methods=["GET"])
def get_browser_location():
    loc = session.get("browser_location")
    if not loc:
        return jsonify({"message": "No browser location stored"}), 404
    return jsonify(loc), 200

# -------------------------
# Upload video processing endpoint (unchanged)
# -------------------------
@app.route("/api/detection/upload", methods=["POST"])
def upload_video():
    if 'user_email' not in session:
        return jsonify({"message": "Unauthorized"}), 401

    if 'video' not in request.files:
        return jsonify({"message": "No video file provided"}), 400
    video = request.files['video']
    if video.filename == '':
        return jsonify({"message": "No video file selected"}), 400

    try:
        video_path = os.path.join(app.config['UPLOAD_FOLDER'], secure_filename(video.filename))
        video.save(video_path)
        # (existing processing omitted for brevity - kept as in your original)
        return jsonify({"message": "Video saved"}), 200
    except Exception as e:
        print("Error processing uploaded video:", e)
        return jsonify({"message": "Failed to process video"}), 500

# -------------------------
# Save detection (client side) - unchanged
# -------------------------
@app.route("/api/detection/save", methods=["POST"])
def save_detection():
    if 'user_email' not in session:
        return jsonify({"message": "Unauthorized"}), 401
    try:
        data = request.json
        image_data = data.get('image')
        latitude = data.get('latitude')
        longitude = data.get('longitude')
        confidence = data.get('confidence')
        img_data = base64.b64decode(image_data.split(',')[1])
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"pothole_{timestamp}.jpg"
        image_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        with open(image_path, 'wb') as f:
            f.write(img_data)
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO complaints (location, latitude, longitude, status, confidence, image_path, reporter_email, reported_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, ("Auto-detected area", latitude, longitude, "pending", confidence, filename, session.get('user_email'), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        conn.close()
        return jsonify({"message": "Detection saved successfully"}), 200
    except Exception as e:
        print("Error saving detection:", e)
        return jsonify({"message": "Failed to save detection"}), 500

# -------------------------
# Static file serving
# -------------------------
@app.route('/')
def home():
    return redirect('/login.html')

# Serve all HTML files
@app.route('/<path:filename>.html')
def serve_html(filename):
    # Check for admin-only pages
    if filename == 'index' and ('user_role' not in session or session['user_role'] != 'admin'):
        return redirect('/login.html')
    
    # Check for logged-in only pages
    if filename == 'users' and 'user_role' not in session:
        return redirect('/login.html')

    try:
        return send_from_directory('.', f'{filename}.html')
    except:
        return "Page not found", 404

# Serve static assets (CSS, JS)
@app.route('/<path:filename>.css')
def serve_css(filename):
    try:
        return send_from_directory('.', f'{filename}.css', mimetype='text/css')
    except:
        return "File not found", 404

@app.route('/<path:filename>.js')
def serve_javascript(filename):
    try:
        return send_from_directory('.', f'{filename}.js', mimetype='application/javascript')
    except:
        return "File not found", 404

# Handle additional static files if needed
@app.route('/static/<path:filename>')
def serve_static(filename):
    try:
        return send_from_directory('static', filename)
    except:
        return "File not found", 404

if __name__ == "__main__":
    # Ensure the process will be able to import numpy inside routes
    import numpy as np
    app.run(host="0.0.0.0", port=5000, debug=True)
