
Bước 1: Đẩy lên registry carksy
❯ sudo docker login registry.hackathon-1.carsky.io -u aivl@hackathon.fpt.com
Password: 
****


sudo docker tag ai-test-gateway:latest registry.hackathon-1.carsky.io/ai-test-gateway:latest

docker push registry.hackathon-1.carsky.io/ai-test-gateway:latest

Bước 2: Add Node và config
![alt text](image.png)
![alt text](image-1.png)

Bước 3: Deploy nhưng lỗi ở container sau
![alt text](image-2.png)
Nhờ mentor giải đáp ạ
