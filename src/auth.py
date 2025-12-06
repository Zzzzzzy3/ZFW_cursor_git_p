import json
import time
from pathlib import Path
from typing import Optional
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin

DATA_DIR = Path("data")
USERS_FILE = DATA_DIR / "users.json"

class User(UserMixin):
    def __init__(self, id, username, password_hash, created_at=None):
        self.id = id
        self.username = username
        self.password_hash = password_hash
        self.created_at = created_at or time.time()

    @staticmethod
    def get(user_id):
        users = UserManager.load_users()
        user_data = users.get(str(user_id))
        if not user_data:
            return None
        return User(
            id=user_data["id"],
            username=user_data["username"],
            password_hash=user_data["password_hash"],
            created_at=user_data.get("created_at")
        )

    @staticmethod
    def get_by_username(username):
        users = UserManager.load_users()
        for uid, udata in users.items():
            if udata["username"] == username:
                return User(
                    id=udata["id"],
                    username=udata["username"],
                    password_hash=udata["password_hash"],
                    created_at=udata.get("created_at")
                )
        return None

class UserManager:
    @staticmethod
    def load_users():
        if not USERS_FILE.exists():
            return {}
        try:
            return json.loads(USERS_FILE.read_text("utf-8"))
        except Exception:
            return {}

    @staticmethod
    def save_users(users):
        USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        USERS_FILE.write_text(json.dumps(users, ensure_ascii=False, indent=2), "utf-8")

    @staticmethod
    def create_user(username, password):
        if User.get_by_username(username):
            return None  # User already exists
        
        users = UserManager.load_users()
        user_id = str(int(time.time() * 1000))
        password_hash = generate_password_hash(password)
        
        users[user_id] = {
            "id": user_id,
            "username": username,
            "password_hash": password_hash,
            "created_at": time.time()
        }
        UserManager.save_users(users)
        return User(user_id, username, password_hash)

    @staticmethod
    def verify_user(username, password):
        user = User.get_by_username(username)
        if user and check_password_hash(user.password_hash, password):
            return user
        return None

    @staticmethod
    def list_all_users():
        """获取所有用户列表"""
        users = UserManager.load_users()
        result = []
        for uid, udata in users.items():
            result.append({
                "id": udata["id"],
                "username": udata["username"],
                "created_at": udata.get("created_at")
            })
        # 按创建时间倒序排列
        result.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return result

    @staticmethod
    def delete_user(user_id):
        """删除指定用户"""
        users = UserManager.load_users()
        if str(user_id) in users:
            del users[str(user_id)]
            UserManager.save_users(users)
            return True
        return False