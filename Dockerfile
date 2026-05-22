FROM nikolaik/python-nodejs:python3.11-nodejs18

WORKDIR /app

# Copy requirements and install Python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy package.json and install Node deps
COPY package.json .
RUN npm install

# Copy bot script
COPY s4.py .

# Create directories that might be needed
RUN mkdir -p user_data

# Command to run the bot
CMD ["python", "s4.py"]