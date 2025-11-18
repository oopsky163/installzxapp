import paramiko
from scp import SCPClient
import csv
import threading
from concurrent.futures import ThreadPoolExecutor
import os
import sys
import datetime
import argparse
import socket
import subprocess
import time
from tabulate import tabulate
import re
import requests
import http.server
import socketserver

class DeviceStatus:
    def __init__(self, ip):
        self.ip = ip
        self.online = None
        self.ssh_connected = None
        self.file_copied = None
        self.script_executed = None
        self.execution_result = None
        self.version_match = None
        self.expected_version = None
        self.actual_version = None
        self.error_message = ""
        self.start_time = None
        self.end_time = None
        self.execution_output = ""

class DeviceDeployer:
    def __init__(self, username='linaro', password='password', script_args='reboot', script_name='zxapp.sh', ota_name='app/1.0.257/zxm-app-1.0.257-251013-beta.sh'):
        self.username = username
        self.password = password
        self.script_args = script_args
        self.device_statuses = {}  # ip -> DeviceStatus
        self.lock = threading.Lock()
        self.log_messages = []  # 存储所有日志消息
        self.output_dir = self.create_output_directory()
        self.ota_name = ota_name
        self.oss_url = f"https://zxcm-iot-ota.oss-cn-beijing.aliyuncs.com/{self.ota_name}"
        self.is_ota = False
        self.local_ip = self.get_local_ip()
        self.local_url = f"http://{self.local_ip}:8888/{script_name}"
        
        # 判断是否是ota
        if script_name  == "zxapp.sh" :
            self.script_name = self.ota_name.split('/')[-1]
            self.is_ota = True
            self.log_message(f"ota_name： {self.ota_name} ")
            self.log_message(f"script_name： {self.script_name} ")
            self.log_message(f"从oss下载安装包： {self.oss_url} ")
            self.download_file(self.oss_url) #下载文件到本地
            self.local_url = f"http://{self.local_ip}:8888/zxapp/{self.script_name}"
            self.start_http_server() #启动本地http服务
        else:     
            self.script_name = script_name
            self.log_message(f"从本机推送安装包： {self.script_name} ")
            
        # 提取版本号
        self.expected_version = self.extract_version_from_filename(self.script_name)       
        
    def create_output_directory(self):
        """创建输出目录"""
        output_dir = "result"
        if not os.path.exists(output_dir):
            os.makedirs(output_dir)
        return output_dir
    
    def log_message(self, message, console_output=True):
        """记录日志消息"""
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_entry = f"[{timestamp}] {message}"
        self.log_messages.append(log_entry)
        if console_output:
            print(log_entry)
        
    def extract_version_from_filename(self, filename):
        """从脚本文件名中提取版本号"""
        # 匹配类似 zxm-app-beta-1.0.172-20250928-120055.sh 的格式
        # version_pattern = r'(\d+\.\d+\.\d+)'
        # match = re.search(version_pattern, filename)
        match = re.search(r'(\d+\.\d+\.\d+-\d+-[a-zA-Z]+)', filename)
        if match:
            return match.group(1)
        else:
            self.log_message(f"⚠️  无法从文件名 {filename} 中提取版本号")
            return None
        
    def is_valid_ip(self, ip):
        """验证IP地址格式是否正确"""
        try:
            socket.inet_aton(ip)
            return True
        except socket.error:
            return False
    
    def check_device_online(self, ip, timeout=2):
        """检查设备是否在线（使用ping）"""
        try:
            # Windows 和 Linux/macOS 的ping命令参数不同
            if os.name == 'nt':  # Windows
                command = ['ping', '-n', '1', '-w', str(timeout * 1000), ip]
            else:  # Linux/macOS
                command = ['ping', '-c', '1', '-W', str(timeout), ip]
            
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout+1)
            return result.returncode == 0
        except (subprocess.TimeoutExpired, Exception):
            return False
    
    def ssh_connect(self, ip, timeout=10):
        """建立SSH连接"""
        if not self.is_valid_ip(ip):
            return None, "IP地址格式错误"
            
        try:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(ip, username=self.username, password=self.password, timeout=timeout)
            return client, "连接成功"
        except paramiko.AuthenticationException:
            return None, "认证失败（用户名或密码错误）"
        except paramiko.SSHException as e:
            return None, f"SSH连接错误: {str(e)}"
        except socket.timeout:
            return None, "连接超时"
        except Exception as e:
            return None, f"连接失败: {str(e)}"
    
    def check_remote_file_exists(self, ssh_client, remote_path):
        """
        检查远程设备上文件是否已存在
        
        Args:
            ssh_client: SSH客户端连接
            remote_path: 远程文件路径
        
        Returns:
            bool: 文件是否存在
        """
        try:
            # 执行ls命令检查文件是否存在
            check_command = f"ls {remote_path}"
            stdin, stdout, stderr = ssh_client.exec_command(check_command)
            
            # 等待命令执行完成
            exit_status = stdout.channel.recv_exit_status()
            
            if exit_status == 0:
                # 文件存在，获取文件大小
                size_command = f"stat -c%s {remote_path}"
                stdin, stdout, stderr = ssh_client.exec_command(size_command)
                file_size = stdout.read().decode().strip()
                self.log_message(f"远程文件已存在: {remote_path} (大小: {file_size} 字节)")
                return True
            else:
                return False
                
        except Exception as e:
            self.log_message(f"检查远程文件时出错: {e}")
            return False

    def get_local_ip(self):
        """
        获取本机IP地址[citation:2][citation:8]
        """
        try:
            # 创建一个socket连接来获取本地IP
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                # 这并不会真正发送数据包
                s.connect(("8.8.8.8", 80))
                local_ip = s.getsockname()[0]
            self.log_message(f"获取到本地IP: {local_ip}")
            return local_ip
        except Exception as e:
            self.log_message(f"无法通过socket获取IP: {e}，尝试备用方法")
            try:
                # 备用方法[citation:2]
                hostname = socket.gethostname()
                local_ip = socket.gethostbyname(hostname)
                self.log_message(f"通过主机名获取到本地IP: {local_ip}")
                return local_ip
            except Exception as e:
                self.log_message(f"获取本地IP失败: {e}")
                return "127.0.0.1"

    def start_http_server(self,port=8888):
        """在后台线程中启动HTTP服务器"""
        os.chdir(os.path.dirname(os.path.abspath(__file__)))
        
        def run_server():
            with socketserver.TCPServer(("", port), http.server.SimpleHTTPRequestHandler) as httpd:
                self.log_message(f"HTTP服务已在后台启动，端口: {port}")
                httpd.serve_forever()
        
        # 创建并启动守护线程
        server_thread = threading.Thread(target=run_server)
        server_thread.daemon = True  # 设置为守护线程，主程序退出时自动结束
        server_thread.start()
        
        return server_thread

                
    def download_file(self, url, filename=None):
        """
        从URL下载文件
        
        Args:
            url: 文件URL
            filename: 保存的文件名，如果为None则使用URL中的文件名
        """
        try:     
            
            # 如果没有指定文件名，从URL中提取
            if filename is None:
                filename = url.split('/')[-1]
                
            if os.path.exists(f"./zxapp/{filename}"):                
                self.log_message(f"{filename}文件已下载,无需再下载。")
                return filename
                
            # 发送GET请求
            response = requests.get(url, stream=True)
            response.raise_for_status()  # 检查请求是否成功
            
            # 写入文件
            with open(f"./zxapp/{filename}", 'wb') as file:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        file.write(chunk)
            
            self.log_message(f"文件已下载: {filename}")
            return filename
            
        except requests.exceptions.RequestException as e:
            self.log_message(f"下载失败: {e}")
            return None
    
    def copy_file(self, ssh_client, ip):
        """拷贝文件到设备"""
        self.log_message(f"准备拷贝文件到设备...")
        try:            
            # 检查文件是否已存在
            remote_file_path = f"/home/{self.username}/{self.script_name}"
            ssh_client.exec_command(f'sudo rm zxm-app* -rf') # 清理旧的文件
            if self.check_remote_file_exists(ssh_client, remote_file_path):
                self.log_message("文件已存在，跳过下载")
                return True, f"文件已经存在设备{ip}，无需操作"
                
            if self.is_ota: 
                #############使用WGET下载####################
                self.log_message(f"从wget下载文件到设备...")
                # 确保目标目录存在
                ssh_client.exec_command(f'mkdir -p /home/{self.username}/')
                # ssh_client.exec_command(f'wget {self.oss_url}')
                # stdin, stdout, stderr = ssh_client.exec_command(f'wget {self.oss_url}')
                
                # 从oss下载：
                # self.log_message(f"正在下载文件: {self.oss_url}")
                # stdin, stdout, stderr = ssh_client.exec_command(f"wget -O {remote_file_path} '{self.oss_url}'")
                
                # 从本地htt服务下载
                self.log_message(f"正在设备{ip}上下载文件: {self.local_url}")
                stdin, stdout, stderr = ssh_client.exec_command(f"wget -O {remote_file_path} '{self.local_url}'")
                
                # 等待命令执行完成
                exit_status = stdout.channel.recv_exit_status()
                
                if exit_status == 0:
                    self.log_message("文件下载到远程主机成功!")
                else:
                    error_msg = stderr.read().decode()
                    self.log_message(f"远程下载失败: {error_msg}")
                
                # 设置执行权限
                ssh_client.exec_command(f'sudo chmod +x /home/{self.username}/{self.script_name}')
                return True, "文件拷贝成功"  
            else:                     
                #############使用scp推送####################
                self.log_message(f"通过scp拷贝文件到设备...")
                with SCPClient(ssh_client.get_transport()) as scp:
                    # 确保目标目录存在
                    ssh_client.exec_command(f'mkdir -p /home/{self.username}/')
                    scp.put(self.script_name, f'/home/{self.username}/{self.script_name}')
                    # 设置执行权限
                    ssh_client.exec_command(f'sudo chmod +x /home/{self.username}/{self.script_name}')
                    return True, "文件拷贝成功"    
        except Exception as e:
            return False, f"文件拷贝失败: {str(e)}"
    
    def install_app(self, ssh_client, ip, command, timeout = 90):
        """在设备上执行命令"""
        try:
            self.log_message(f"在设备{ip}上执行命令: {command} ...")
            ssh_client.exec_command("sudo  touch /etc/firmware-version")
            stdin, stdout, stderr = ssh_client.exec_command(command, get_pty=True, timeout = timeout)
            
            # 读取命令输出
            output_lines = []
            start_time = time.time()
            time.sleep(0.1)
            updated = False
            deltatime=0
            
            # 收集脚本执行日志
            while deltatime < timeout: 
                deltatime = time.time() - start_time                
                time.sleep(0.1)
                # self.log_message(f"在设备{ip}上执行命令{deltatime}秒")
                # 检查命令是否完成
                if stdout.channel.exit_status_ready():
                    break
                
                # 读取可用输出
                if stdout.channel.recv_ready():
                    line = stdout.channel.recv(1024).decode('utf-8', errors='ignore')
                    if line:
                        # self.log_message(line)
                        output_lines.append(line.strip())
                        if "restart admin-http" in line:
                            updated = True
                        if "setup system" in line:
                            time.sleep(5) # 等待设备重启
                            break
                        
            # 整理命令执行信息
            full_output = "\n".join(output_lines)
            
            self.log_message(f"在设备{ip}上检查脚本执行结果...")
            if updated:
                return True, f"在设备{ip}上执行命令成功", full_output
            else:
                error_msg = f"在设备{ip}上执行命令失败"
                return False, error_msg, full_output
                
        except Exception as e:
            return False, f"执行错误: {str(e)}", ""

    def extract_version_from_dpkg(self, dpkg_output):
        """从dpkg输出中提取版本号:cite[8]"""
        if not dpkg_output:
            return "N/A"
        
        lines = dpkg_output.split('\n')
        for line in lines:
            # 查找包含'ii  zxapp'的行，这表示已安装的包:cite[8]
            if line.startswith('ii  zxapp') or ' zxapp ' in line:
                # 分割行并提取版本信息
                parts = line.split()
                if len(parts) >= 3:
                    # 版本通常在包名之后的第二个字段:cite[8]
                    for i, part in enumerate(parts):
                        if part == 'zxapp' and i + 1 < len(parts):
                            return parts[i + 1]
        
        return "N/A"
        
    def check_package_version(self, ssh_client, ip):
        """检查设备上安装的zxapp包版本"""
        try:
            
            # 执行dpkg命令获取zxapp版本
            stdin, stdout, stderr = ssh_client.exec_command('dpkg -l zxapp')
            dpkg_output = stdout.read().decode().strip()
            dpkg_error = stderr.read().decode().strip()
            
            # 如果sudo需要密码，尝试使用echo传递密码
            if "password" in dpkg_error.lower():
                command = f'echo {self.password} | sudo -S dpkg -l zxapp'
                stdin, stdout, stderr = ssh_client.exec_command(command)
                dpkg_output = stdout.read().decode().strip()
                        
            # 从输出中提取版本号
            actual_version = self.extract_version_from_dpkg(dpkg_output)
            
            if "N/A" not in actual_version:
                version_match = (actual_version == self.expected_version)
                
                if version_match:
                    return True, f"版本匹配: 期望 {self.expected_version}, 实际 {actual_version}", actual_version
                else:
                    return False, f"版本不匹配: 期望 {self.expected_version}, 实际 {actual_version}", actual_version
            else:
                return False, "未找到zxapp包或版本信息", None
                
        except Exception as e:
            return False, f"检查版本时发生错误: {str(e)}", None
    
    def deploy_to_device(self, ip):
        """部署到单个设备的主函数"""
        status = DeviceStatus(ip)
        status.start_time = datetime.datetime.now()
        status.expected_version = self.expected_version
        
        with self.lock:
            self.device_statuses[ip] = status
        
        self.log_message(f"\n🚀 开始部署到设备 {ip}")
        if self.expected_version:
            self.log_message(f"📋 期望版本: {self.expected_version}")
        
        # 1. 检查设备是否在线
        status.online = self.check_device_online(ip)
        if not status.online:
            status.error_message = "设备不在线"
            status.end_time = datetime.datetime.now()
            self.log_message(f"❌ 设备 {ip} 不在线")
            return False
        
        self.log_message(f"✅ 设备 {ip} 在线")
        
        # 2. 建立SSH连接
        ssh_client, connect_message = self.ssh_connect(ip)
        if not ssh_client:
            status.ssh_connected = False
            status.error_message = connect_message
            status.end_time = datetime.datetime.now()
            self.log_message(f"❌ SSH连接失败: {connect_message}")
            return False
        
        status.ssh_connected = True
        self.log_message(f"✅ SSH连接成功")
        command = ''
        
        try:
            # 3. 检查当前版本（部署前）
            if self.expected_version:
                self.log_message(f"🔍 检查部署前版本...")
                pre_check_success, pre_check_message, pre_version = self.check_package_version(ssh_client, ip)
                if pre_check_success:
                    self.log_message(f"📊 部署前版本: {pre_version}")
                else:  
                    self.log_message(f"⚠️  部署前版本检查: {pre_check_message}")     #版本不匹配，打印版本差异        
                    
                    # 清理日志
                    # self.log_message(f"清理 {ip} 的日志：/userdata/log/")
                    # stdin, stdout, stderr = ssh_client.exec_command('sudo rm -rf  /userdata/log/*log.*')
                    # stdin, stdout, stderr = ssh_client.exec_command('sudo rm -rf  /var/log/*')
                    # stdin, stdout, stderr = ssh_client.exec_command('sudo reboot')
                    
                    # 4. 拷贝文件
                    copy_success, copy_message = self.copy_file(ssh_client, ip)
                    status.file_copied = copy_success
                    if not copy_success:
                        status.error_message = copy_message
                        status.end_time = datetime.datetime.now()
                        self.log_message(f"❌ 文件拷贝失败: {copy_message}")
                        return False
                    
                    self.log_message(f"✅ 文件拷贝成功")
                    
                    # 5. 执行命令
                    command = f'/home/{self.username}/{self.script_name} {self.script_args}'
                    execute_success, execute_message, output = self.install_app(ssh_client, ip, command)
                    status.script_executed = True
                    status.execution_output = output
                    
                    if not execute_success:
                        status.error_message = execute_message
                        status.end_time = datetime.datetime.now()
                        self.log_message(f"❌ 命令执行失败: {execute_message}")
                        if output:
                            self.log_message(f"   输出: {output}")
                        return False
                    
                    self.log_message(f"✅ 命令执行成功")
                    if output:
                        self.log_message(f"   输出: {output}")
                        
            if 'reboot' in command:
                # 等待设备重启完成
                self.log_message("设备正在重启...")
                
                # 重新连接（因为重启后连接会断开）
                self.log_message("重新连接到设备...")
                ssh_client.close()
                
                # 等待并重试连接
                ssh_client = None
                start_time = time.time()
                deltatime = 0
                timeout = 60
                while deltatime < timeout: 
                    time.sleep(2)
                    deltatime = time.time() - start_time
                    ssh_client, connect_message = self.ssh_connect(ip)
                    if ssh_client:
                        self.log_message(f"✅ SSH重新连接成功")
                        break
                if 'reboot' in command and not ssh_client:
                    self.log_message(f"❌ SSH重新连接失败: {connect_message}")
                    
            # 6. 验证版本（部署后）
            if self.expected_version:
                self.log_message(f"🔍 验证部署后版本...")
                time.sleep(5)  # 等待一段时间让安装完成
                version_success, version_message, actual_version = self.check_package_version(ssh_client, ip)
                status.actual_version = actual_version
                status.version_match = version_success
                
                if version_success:
                    status.execution_result = True
                    self.log_message(f"✅ 版本验证成功: {version_message}")
                else:
                    status.execution_result = False
                    status.error_message = version_message
                    self.log_message(f"❌ 版本验证失败: {version_message}")
            else:
                # 如果没有版本信息，只检查命令执行是否成功
                status.execution_result = execute_success
                if not execute_success:
                    status.error_message = execute_message
            
            status.end_time = datetime.datetime.now()
            
            if status.execution_result:
                self.log_message(f"🎉 设备 {ip} 部署完成并验证成功")
            else:
                self.log_message(f"❌ 设备 {ip} 部署失败")
            
            return status.execution_result
            
        except Exception as e:
            error_msg = f"部署过程中发生异常: {str(e)}"
            status.error_message = error_msg
            status.end_time = datetime.datetime.now()
            self.log_message(f"❌ 部署到 {ip} 时发生错误: {error_msg}")
            return False
        finally:
            ssh_client.close()

    def read_devices_from_csv(self, csv_file='sn_info.csv'):
        """从CSV文件读取设备IP"""
        devices = []
        try:
            # 常见编码列表（按优先级排序）
            encodings_to_try = [
                'utf-8-sig',  # 带BOM的UTF-8
                'gb18030',    # 中文标准编码
                'gbk',        # 中文扩展
                'gb2312',     # 简体中文
                'utf-8',      # 标准UTF-8
                'latin1',     # 西欧语言
                'cp936',      # Windows简体中文
            ]
            
            for encoding in encodings_to_try:
                try:
                    self.log_message(f"🔄 尝试使用编码: {encoding}")
                    with open(csv_file, 'r', newline='', encoding=encoding) as file:
                        reader = csv.reader(file)
                        header_skipped = False
                        
                        for row_num, row in enumerate(reader, 1):
                            if not row or len(row) < 2:
                                continue
                            
                            if not row[1].strip():
                                continue
                            
                            ip = row[1].strip()
                            
                            # 跳过表头
                            if not header_skipped and (ip.lower() in ['ip', 'ip地址', 'ip address']):
                                header_skipped = True
                                continue
                            
                            # 验证IP地址
                            if self.is_valid_ip(ip):
                                devices.append(ip)
                            else:
                                self.log_message(f"⚠️  跳过无效的IP地址: {ip}")
                        
                        self.log_message(f"✅ 使用编码 {encoding} 成功读取 {len(devices)} 个IP地址")
                        return devices
                        
                except UnicodeDecodeError:
                    continue
                except Exception as e:
                    self.log_message(f"⚠️  编码 {encoding} 读取异常: {str(e)}")
                    continue
            
            # 如果所有编码都失败，使用errors参数
            self.log_message("🚨 尝试使用errors='ignore'模式读取")
            with open(csv_file, 'r', newline='', encoding='utf-8', errors='ignore') as file:
                reader = csv.reader(file)
                header_skipped = False
                
                for row in reader:
                    if not row or len(row) < 2 or not row[1].strip():
                        continue
                    
                    ip = row[1].strip()
                    
                    if not header_skipped and (ip.lower() in ['ip', 'ip地址', 'ip address']):
                        header_skipped = True
                        continue
                    
                    if self.is_valid_ip(ip):
                        devices.append(ip)
                    else:
                        self.log_message(f"⚠️  跳过无效的IP地址: {ip}")
                
                return devices
                
        except FileNotFoundError:
            self.log_message(f"❌ 找不到文件 {csv_file}")
            self.log_message(f"   当前工作目录: {os.getcwd()}")
            self.log_message(f"   目录文件列表: {[f for f in os.listdir('.') if f.endswith('.csv')]}")
            return []
        except Exception as e:
            self.log_message(f"❌ 读取CSV文件时发生错误: {str(e)}")
            return []
        
    def read_devices_from_csv1(self, csv_file='device_info.csv'):
        """从CSV文件读取设备IP"""
        devices = []
        try:
            with open(csv_file, 'r', newline='', encoding='utf-8') as file:
                reader = csv.reader(file)
                header_skipped = False
                for row in reader:
                    if not row or not row[1].strip():
                        continue
                    
                    ip = row[1].strip()
                    
                    if not header_skipped and (ip.lower() == 'ip' or ip.lower() == 'ip地址'):
                        header_skipped = True
                        continue
                    
                    if self.is_valid_ip(ip):
                        devices.append(ip)
                    else:
                        self.log_message(f"⚠️  跳过无效的IP地址: {ip}")
                        
            return devices
        except FileNotFoundError:
            self.log_message(f"❌ 找不到文件 {csv_file}")
            self.log_message(f"   当前目录文件列表: {os.listdir('.')}")
            return []
        except Exception as e:
            self.log_message(f"❌ 读取CSV文件时发生错误: {str(e)}")
            return []
    
    def check_script_exists(self):
        """检查脚本文件是否存在"""
        if not os.path.exists(self.script_name):
            self.log_message(f"❌ 找不到脚本文件 {self.script_name}")
            self.log_message(f"   当前目录文件列表: {os.listdir('.')}")
            return False
        return True
    
    def print_status_table(self):
        """打印设备状态表格"""
        table_data = []
        
        for ip, status in self.device_statuses.items():
            # 在线状态
            online_status = "✅ 在线" if status.online else "❌ 离线"
            
            # SSH连接状态
            ssh_status = "✅ 成功" if status.ssh_connected else "❌ 失败"
            if status.ssh_connected is None:
                ssh_status = "⏳ 未尝试"
            
            # 文件拷贝状态
            copy_status = "✅ 成功" if status.file_copied else "❌ 失败"
            if status.file_copied is None:
                copy_status = "⏳ 未尝试"
            
            # 脚本执行状态
            execute_status = "✅ 成功" if status.script_executed else "❌ 失败"
            if status.script_executed is None:
                execute_status = "⏳ 未尝试"
            
            # 版本匹配状态
            if status.version_match is True:
                version_status = "✅ 匹配"
            elif status.version_match is False:
                version_status = "❌ 不匹配"
            else:
                version_status = "⏳ 未验证"
            
            # 执行结果（基于版本验证）
            if status.execution_result is True:
                result_status = "✅ 成功"
            elif status.execution_result is False:
                result_status = "❌ 失败"
            else:
                result_status = "⏳ 未执行"
            
            # 版本信息
            version_info = f"期望:{status.expected_version or 'N/A'}"
            if status.actual_version:
                version_info += f"\n实际:{status.actual_version}"
            
            # 执行时间
            if status.start_time and status.end_time:
                duration = (status.end_time - status.start_time).total_seconds()
                time_str = f"{duration:.1f}s"
            else:
                time_str = "N/A"
            
            table_data.append([
                ip,
                online_status,
                ssh_status,
                copy_status,
                execute_status,
                version_status,
                result_status,
                version_info,
                status.error_message or "无",
                time_str
            ])
        
        headers = [
            "IP地址", 
            "在线状态", 
            "SSH连接", 
            "文件拷贝", 
            "脚本执行", 
            "版本匹配", 
            "执行结果", 
            "版本信息",
            "错误信息", 
            "耗时"
        ]
        
        self.log_message("\n" + "="*140)
        self.log_message("📊 设备部署状态详情")
        self.log_message("="*140)
        self.log_message(tabulate(table_data, headers=headers, tablefmt="grid", stralign="left"))
    
    def print_summary(self):
        """打印部署总结"""
        total_devices = len(self.device_statuses)
        successful = sum(1 for status in self.device_statuses.values() 
                        if status.execution_result is True)
        failed = total_devices - successful
        
        online_devices = sum(1 for status in self.device_statuses.values() 
                           if status.online is True)
        ssh_success = sum(1 for status in self.device_statuses.values() 
                         if status.ssh_connected is True)
        copy_success = sum(1 for status in self.device_statuses.values() 
                          if status.file_copied is True)
        version_match = sum(1 for status in self.device_statuses.values() 
                          if status.version_match is True)
        
        success_rate = (successful / total_devices * 100) if total_devices > 0 else 0
        online_rate = (online_devices / total_devices * 100) if total_devices > 0 else 0
        version_match_rate = (version_match / total_devices * 100) if total_devices > 0 else 0
        
        self.log_message("\n" + "="*60)
        self.log_message("📊 部署统计总结")
        self.log_message("="*60)
        self.log_message(f"总设备数: {total_devices}")
        self.log_message(f"在线设备: {online_devices} ({online_rate:.1f}%)")
        self.log_message(f"SSH连接成功: {ssh_success}")
        self.log_message(f"文件拷贝成功: {copy_success}")
        self.log_message(f"版本匹配成功: {version_match} ({version_match_rate:.1f}%)")
        self.log_message(f"成功部署: {successful} ({success_rate:.1f}%)")
        self.log_message(f"部署失败: {failed}")
        
        # 显示失败设备详情
        failed_devices = [ip for ip, status in self.device_statuses.items() 
                         if status.execution_result is not True]
        if failed_devices:
            self.log_message(f"\n❌ 失败设备: {', '.join(failed_devices)}")
    
    def save_log_file(self):
        """保存完整的日志文件"""
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        log_filename = os.path.join(self.output_dir, f"deployment_log_{timestamp}.log")
        
        with open(log_filename, 'w', encoding='utf-8') as f:
            f.write("设备批量部署完整日志\n")
            f.write("=" * 80 + "\n")
            f.write(f"部署时间: {datetime.datetime.now()}\n")
            f.write(f"脚本文件: {self.script_name}\n")
            f.write(f"期望版本: {self.expected_version or 'N/A'}\n")
            f.write(f"脚本参数: {self.script_args}\n")
            f.write(f"SSH用户: {self.username}\n")
            f.write(f"输出目录: {self.output_dir}\n\n")
            
            for log_entry in self.log_messages:
                f.write(log_entry + "\n")
        
        self.log_message(f"📝 完整日志已保存到: {log_filename}")
        return log_filename
    
    def save_detailed_report(self):
        """保存详细部署报告"""
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        report_filename = os.path.join(self.output_dir, f"deployment_detailed_report_{timestamp}.txt")
        
        with open(report_filename, 'w', encoding='utf-8') as f:
            f.write("详细设备部署报告\n")
            f.write("=" * 80 + "\n")
            f.write(f"部署时间: {datetime.datetime.now()}\n")
            f.write(f"脚本文件: {self.script_name}\n")
            f.write(f"期望版本: {self.expected_version or 'N/A'}\n")
            f.write(f"脚本参数: {self.script_args}\n")
            f.write(f"SSH用户: {self.username}\n")
            f.write(f"输出目录: {self.output_dir}\n\n")
            
            for ip, status in self.device_statuses.items():
                f.write(f"设备: {ip}\n")
                f.write(f"在线状态: {'在线' if status.online else '离线'}\n")
                f.write(f"SSH连接: {'成功' if status.ssh_connected else '失败'}\n")
                f.write(f"文件拷贝: {'成功' if status.file_copied else '失败'}\n")
                f.write(f"脚本执行: {'执行' if status.script_executed else '未执行'}\n")
                f.write(f"版本匹配: {'匹配' if status.version_match else '不匹配' if status.version_match is False else '未验证'}\n")
                f.write(f"期望版本: {status.expected_version or 'N/A'}\n")
                f.write(f"实际版本: {status.actual_version or 'N/A'}\n")
                f.write(f"执行结果: {'成功' if status.execution_result else '失败' if status.execution_result is False else '未知'}\n")
                f.write(f"错误信息: {status.error_message or '无'}\n")
                
                if status.start_time and status.end_time:
                    duration = (status.end_time - status.start_time).total_seconds()
                    f.write(f"执行耗时: {duration:.1f}秒\n")
                
                if status.execution_output:
                    f.write(f"执行输出:\n{status.execution_output}\n")
                
                f.write("-" * 40 + "\n")
        
        self.log_message(f"📋 详细报告已保存到: {report_filename}")
        return report_filename
    
    def save_success_failed_lists(self):
        """保存成功和失败设备列表"""
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # 保存成功设备列表
        successful_devices = [ip for ip, status in self.device_statuses.items() 
                             if status.execution_result is True]
        if successful_devices:
            success_filename = os.path.join(self.output_dir, f"successful_devices_{timestamp}.txt")
            with open(success_filename, 'w', encoding='utf-8') as f:
                f.write("# 成功部署的设备列表\n")
                f.write(f"# 生成时间: {datetime.datetime.now()}\n")
                f.write(f"# 脚本文件: {self.script_name}\n")
                f.write(f"# 期望版本: {self.expected_version or 'N/A'}\n")
                f.write(f"# 总数: {len(successful_devices)}\n\n")
                for ip in successful_devices:
                    f.write(f"{ip}\n")
            self.log_message(f"✅ 成功设备列表已保存到: {success_filename}")
        
        # 保存失败设备列表
        failed_devices = [(ip, status.error_message) for ip, status in self.device_statuses.items() 
                         if status.execution_result is not True]
        if failed_devices:
            failed_filename = os.path.join(self.output_dir, f"failed_devices_{timestamp}.txt")
            with open(failed_filename, 'w', encoding='utf-8') as f:
                f.write("# 部署失败的设备列表\n")
                f.write(f"# 生成时间: {datetime.datetime.now()}\n")
                f.write(f"# 脚本文件: {self.script_name}\n")
                f.write(f"# 期望版本: {self.expected_version or 'N/A'}\n")
                f.write(f"# 总数: {len(failed_devices)}\n\n")
                f.write("IP地址\t错误信息\n")
                f.write("-" * 80 + "\n")
                for ip, error in failed_devices:
                    f.write(f"{ip}\t{error}\n")
            self.log_message(f"❌ 失败设备列表已保存到: {failed_filename}")

def parse_arguments():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(description='批量部署设备脚本')
    parser.add_argument('--username', '-u', default='linaro', help='SSH用户名 (默认: linaro)')
    parser.add_argument('--password', '-p', default='ZXcm_1@2#3', help='SSH密码 (默认: password)')
    parser.add_argument('--script-args', '-a', default='', help='传递给脚本的参数 (默认: reboot)')
    parser.add_argument('--script-name', '-s',  default='zxapp.sh',  help='要部署的脚本文件名')
    parser.add_argument('--ota-name', '-o',  default='app/1.0.257/zxm-app-1.0.257-251013-beta.sh', help='要部署的ota文件名')
    parser.add_argument('--csv-file', '-c', default='device_info.csv', help='设备列表CSV文件 (默认: device_info.csv)')
    parser.add_argument('--threads', '-t', type=int, default=5, help='并发线程数 (默认: 5)')
    parser.add_argument('--timeout', '-to', type=int, default=15, help='SSH连接超时时间(秒) (默认: 15)')
    
    return parser.parse_args()

def main():
    # 安装tabulate库检查
    try:
        import tabulate
    except ImportError:
        self.log_message("❌ 需要安装tabulate库，请运行: pip install tabulate")
        sys.exit(1)
    
    # 解析命令行参数
    args = parse_arguments()
    
    # 创建部署器实例
    deployer = DeviceDeployer(
        username=args.username,
        password=args.password,
        script_args=args.script_args,
        script_name=args.script_name,
        ota_name=args.ota_name
    )
    
    # 检查脚本文件是否存在
    # if not deployer.check_script_exists():
        # sys.exit(1)
    
    # 读取设备列表
    devices = deployer.read_devices_from_csv(args.csv_file)
    if not devices:
        deployer.log_message("❌ 没有找到可用的设备IP")
        sys.exit(1)
    
    deployer.log_message(f"📋 部署配置:")
    deployer.log_message(f"  ota文件: {deployer.ota_name}")
    deployer.log_message(f"  脚本文件: {deployer.script_name}")
    deployer.log_message(f"  期望版本: {deployer.expected_version or '未提取到版本'}")
    deployer.log_message(f"  脚本参数: {deployer.script_args}")
    deployer.log_message(f"  SSH用户: {deployer.username}")
    deployer.log_message(f"  设备文件: {args.csv_file}")
    deployer.log_message(f"  并发线程: {min(args.threads, len(devices))}")
    deployer.log_message(f"  超时时间: {args.timeout}秒")
    deployer.log_message(f"  输出目录: {deployer.output_dir}")
    deployer.log_message(f"  找到 {len(devices)} 个有效设备")
    deployer.log_message("开始批量部署...\n")
    
    # 设置最大线程数
    max_workers = min(args.threads, len(devices))
    
    # 使用线程池进行批量部署
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_ip = {executor.submit(deployer.deploy_to_device, ip): ip for ip in devices}
        
        for future in future_to_ip:
            ip = future_to_ip[future]
            try:
                future.result()
            except Exception as e:
                deployer.log_message(f"❌ 处理设备 {ip} 时发生未预期异常: {str(e)}")
    
    # 输出详细状态表格
    deployer.print_status_table()
    
    # 输出总结
    deployer.print_summary()
    
    # 保存所有结果文件
    deployer.save_log_file()
    deployer.save_detailed_report()
    deployer.save_success_failed_lists()
    
    # 根据部署结果返回退出码
    failed_count = sum(1 for status in deployer.device_statuses.values() 
                      if status.execution_result is not True)
    
    if failed_count > 0:
        deployer.log_message(f"\n⚠️  有 {failed_count} 个设备部署失败，请检查 {deployer.output_dir} 目录中的报告文件进行后续处理。")
        sys.exit(1)
    else:
        deployer.log_message(f"\n🎉 所有设备部署成功！结果文件保存在 {deployer.output_dir} 目录中。")
        sys.exit(0)

if __name__ == "__main__":
    main()